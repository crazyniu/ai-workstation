#!/usr/bin/env python3
"""Persistent same-origin API for the home-dev dashboard."""
import hashlib
import filecmp
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import quote, urlparse

import yaml
import egress
import routing_groups as routing
import state

DATA = Path(os.environ.get("DATA_DIR", "/data")) / "dashboard"
CARDS = DATA / "cards.json"
MIHOMO_DIR = Path(os.environ.get("DATA_DIR", "/data")) / "mihomo"
MIHOMO_CONFIG = MIHOMO_DIR / "config.yaml"
MIHOMO = str(Path(os.environ.get("DATA_DIR", "/data")) / "components/current/mihomo/mihomo")
MIHOMO_API = "http://127.0.0.1:9090"
DOWNLOAD_WAIT = 10
GATEWAY_KEYS = ("port", "socks-port", "redir-port", "mixed-port", "external-controller", "external-ui",
                "allow-lan", "bind-address", "tproxy-port", "dns", "tun", "routing-mark", "secret", "ipv6")
NETWORK_OWNED = {"dns": ("enable", "listen"),
                 "tun": ("enable", "device", "auto-route", "auto-detect-interface", "strict-route", "dns-hijack")}


def preserve_gateway_settings(candidate, current, edit_network=False):
    for key in GATEWAY_KEYS:
        if edit_network and key in NETWORK_OWNED and key in candidate:
            value = candidate[key]
            if not isinstance(value, dict):
                raise ValueError(f"{key} 必须是配置对象")
            active = current.get(key) or {}
            for field in NETWORK_OWNED[key]:
                if field in active:
                    value[field] = active[field]
                else:
                    value.pop(field, None)
            if not value and key not in current:
                candidate.pop(key)
        elif key in current:
            candidate[key] = current[key]
        else:
            candidate.pop(key, None)
    state.consolidate_proxy_ports(candidate)

def validate_providers(parsed):
    """Provider caches must stay inside this deployment's Mihomo data directory."""
    for kind in ("proxy-providers", "rule-providers"):
        providers = parsed.get(kind) or {}
        if not isinstance(providers, dict):
            raise ValueError("订阅配置必须为对象")
        for provider in providers.values():
            if not isinstance(provider, dict):
                raise ValueError("订阅配置无效")
            path = provider.get("path")
            if path:
                if not isinstance(path, str) or Path(path).is_absolute() or ".." in Path(path).parts:
                    raise ValueError("订阅缓存必须使用数据目录内的相对路径")
                resolved = (MIHOMO_DIR / path).resolve()
                if not resolved.is_relative_to(MIHOMO_DIR.resolve()) or resolved in (MIHOMO_CONFIG.resolve(), (MIHOMO_DIR / egress.RUNTIME_NAME).resolve()):
                    raise ValueError("订阅缓存必须位于 Mihomo 数据目录内且不能覆盖主配置")
        if kind in parsed:
            parsed[kind] = providers

def provider_download_options(provider):
    # Mihomo applies name exclusions locally when parsing the cached subscription.
    return {key: value for key, value in provider.items() if key != 'exclude-filter'}


def revision(content):
    return hashlib.sha256(content).hexdigest()

def read_cards():
    return state.read(CARDS, [])


def write_cards(cards):
    state.save(CARDS, cards)


def auth_headers():
    secret = (yaml.safe_load(MIHOMO_CONFIG.read_text()) or {}).get("secret", "")
    return {"Authorization": f"Bearer {secret}"} if secret else {}

def controller_request(path, method="GET", body=None, timeout=5):
    if method == "PUT" and path.split("?")[0] == "/configs" and body == {"path": str(MIHOMO_CONFIG)}:
        body = {"path": str(egress.runtime(MIHOMO_CONFIG))}
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(MIHOMO_API + path, data=data, method=method, headers=auth_headers())
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def selections(proxies):
    """Type, members and current choice of every group in a controller listing."""
    return {name: {"type": info.get("type", ""), "now": info.get("now") or "", "all": info["all"]}
            for name, info in proxies.items() if isinstance(info, dict) and isinstance(info.get("all"), list)}


def live_groups():
    proxies = json.loads(controller_request("/proxies")).get("proxies")
    return selections(proxies) if isinstance(proxies, dict) else {}


def requested_exits(data, parsed, current):
    """The exits to select in the running core, and which of them were picked explicitly."""
    picked = data.get("selections") or {}
    if not isinstance(picked, dict) or any(not isinstance(target, str) for target in picked.values()):
        raise ValueError("分组出口无效")
    selectors = {g.get("name") for g in parsed.get("proxy-groups") or [] if isinstance(g, dict) and g.get("type") == "select"}
    picked = {name: target for name, target in picked.items() if name in selectors and target}
    return {**routing.changed_exits(parsed, current), **picked}, set(picked)


def select_exit(name, target):
    controller_request("/proxies/" + quote(name, safe=""), method="PUT", body={"name": target})


def select_exits(chosen, picked):
    """Switch running groups; returns the previous exit of each one switched.

    Mihomo falls back to the first member when a saved exit does not exist, so
    only an exit picked just now has to be available.
    """
    active, previous = live_groups(), {}
    try:
        for name, target in chosen.items():
            group = active.get(name) or {}
            if target not in group.get("all", []):
                if name in picked:
                    raise ValueError(f"分组「{name}」里没有出口「{target}」，请重新选择")
            elif target != group["now"]:
                select_exit(name, target)
                previous[name] = group["now"]
    except Exception:
        restore_exits(previous)
        raise
    return previous


def restore_exits(previous):
    for name, target in previous.items():
        try:
            select_exit(name, target)
        except OSError:
            continue


def close_connections(groups):
    """Let new exits apply at once: open connections stay on the exit they started with."""
    if not groups:
        return
    try:
        for connection in json.loads(controller_request("/connections")).get("connections") or []:
            if set(groups).intersection(connection.get("chains") or []):
                controller_request("/connections/" + quote(str(connection["id"]), safe=""), method="DELETE")
    except (OSError, ValueError, KeyError):
        return


def without_exits(config):
    """The profile without its saved exits, which the running core can switch without a reload."""
    return {**config, "proxy-groups": [{k: v for k, v in group.items() if k != "default-selected"}
                                       if isinstance(group, dict) and group.get("type") == "select" else group
                                       for group in config.get("proxy-groups") or []]}


def live_rule_sets():
    """Size and last download of every rule set the core runs."""
    active = json.loads(controller_request("/providers/rules")).get("providers") or {}
    # Files that stand in for a first download carry the oldest date there is.
    return {name: {"count": info.get("ruleCount", 0), "updated": info["updatedAt"]}
            if info.get("updatedAt", "") > "2000" else {"count": 0, "updated": ""} for name, info in active.items()}


def new_downloads(parsed, current):
    """Linked rule sets without a file of their present link."""
    def source(providers, name):
        provider = providers.get(name) or {}
        return provider.get("url"), provider.get("path")
    providers, previous = parsed.get("rule-providers") or {}, current.get("rule-providers") or {}
    return [name for name, provider in providers.items() if provider.get("type") == "http"
            and (source(providers, name) != source(previous, name)
                 or provider.get("path") and not (MIHOMO_DIR / provider["path"]).is_file())]


def first_contents(provider, previous, saved):
    """What a rule set holds until its first download, or None to let the core wait for it.

    A reload passes no traffic while it downloads a rule set, up to 20 seconds for
    a link that does not answer. With an outdated file the core starts at once and
    downloads in the background; it does so only for sets with an update interval.
    """
    if type(provider.get("interval")) is not int or provider["interval"] <= 0:
        return None
    if saved is not None and all(provider.get(key) == previous.get(key) for key in ("path", "behavior", "format")):
        return saved
    if provider.get("format") != "mrs":
        return b""
    entry = {"domain": "placeholder.invalid", "ipcidr": "192.0.2.0/32"}.get(provider.get("behavior"))
    if entry is None:
        return None
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder, "rules.txt"), Path(folder, "rules.mrs")
        source.write_text(entry + "\n")
        try:
            subprocess.run([MIHOMO, "convert-ruleset", provider["behavior"], "text", str(source), str(target)],
                           capture_output=True, check=True, timeout=20)
            return target.read_bytes()
        except (OSError, subprocess.SubprocessError):
            return None


def await_downloads(names):
    """Give new rule sets a moment to arrive; returns those that have not."""
    deadline = time.monotonic() + DOWNLOAD_WAIT
    while names:
        try:
            active = live_rule_sets()
        except (OSError, ValueError):
            return []
        names = [name for name in names if not active.get(name, {}).get("updated")]
        if time.monotonic() >= deadline:
            break
        if names:
            time.sleep(.3)
    return names


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    def validate_card(self, data):
        name, tag, url, note = (str(data.get(k, "")).strip() for k in ("name", "tag", "url", "note"))
        parsed = urlparse(url)
        if not name or not tag or parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("请填写名称、分类和有效的 HTTP(S) 地址")
        if len(name) > 80 or len(tag) > 40 or len(url) > 500 or len(note) > 240:
            raise ValueError("输入内容过长")
        new_tab = data.get("open_in_new_tab", False)
        if not isinstance(new_tab, bool):
            raise ValueError("新页面打开设置必须是布尔值")
        return {"name": name, "tag": tag, "url": url, "note": note, "open_in_new_tab": new_tab}

    def apply_config(self):
        try:
            result = commit_proxy_config(self.body(4 * 1024 * 1024))
        except ConfigConflict as exc:
            self.reply(409, {"error": str(exc)})
        except Exception as exc:
            self.reply(400, {"error": str(exc) or "导入失败"})
        else:
            self.reply(200, result)


class ConfigConflict(ValueError):
    pass


def commit_proxy_config(data):
    with state.LOCK:
        result = apply_proxy_config(data)
        state.save(state.DASH / 'proxy-state.json', {'configured': True})
        return result


def apply_proxy_config(data):
    temp_path = None
    validation_dir = None
    try:
        content = str(data.get("content", ""))
        filename = str(data.get("filename", "config.yaml"))
        if not content or len(content.encode()) > 2 * 1024 * 1024:
            raise ValueError("配置文件为空或超过 2 MB")
        if (not 1 <= len(filename) <= 120 or Path(filename).name != filename or "\\" in filename
                or any(ord(c) < 32 for c in filename) or not filename.lower().endswith((".yaml", ".yml"))):
            raise ValueError("只支持 .yaml 或 .yml 配置文件")
        old = MIHOMO_CONFIG.read_bytes()
        if data.get("revision") != revision(old):
            raise ConfigConflict("The configuration has changed. Reopen the editor before saving.")
        parsed = yaml.safe_load(content)
        if not isinstance(parsed, dict) or not any(k in parsed for k in ("proxies", "proxy-providers", "proxy-groups")):
            raise ValueError("不是有效的 Mihomo 配置文件")
        validate_providers(parsed)
        current = yaml.safe_load(old)
        # Uploads change nodes and rules while keeping this gateway reachable.
        preserve_gateway_settings(parsed, current, edit_network=data.get("edit_network") is True)
        # Subscriptions may define other host overrides, but the gateway's
        # configured local name must always keep resolving to this installation.
        from state import settings, lan_ip
        hosts = parsed.setdefault("hosts", {})
        if not isinstance(hosts, dict):
            raise ValueError("hosts 必须为域名映射对象")
        hosts[settings()["domain"]] = lan_ip()
        # Ordinary saves keep healthy existing subscriptions offline. Explicit
        # subscription refreshes still fetch every provider, even for the same YAML.
        refresh_providers = set()
        previous_providers = current.get("proxy-providers") or {}
        for name, provider in parsed.get("proxy-providers", {}).items():
            if provider.get("type") != "http":
                continue
            cache = provider.get("path")
            previous = previous_providers.get(name, {})
            if (data.get("refresh_providers") is True
                    or provider_download_options(previous) != provider_download_options(provider)
                    or not cache or not (MIHOMO_DIR / cache).is_file()):
                refresh_providers.add(name)
        removed_providers = previous_providers.keys() - (parsed.get('proxy-providers') or {}).keys()
        if parsed != current or refresh_providers:
            routing.merge_subscription_nodes(parsed, removed_providers)
        chosen, picked = requested_exits(data, parsed, current)
        if chosen and not refresh_providers and without_exits(parsed) == without_exits(current):
            previous = select_exits(chosen, picked)
            try:
                if parsed != current:
                    state.write_config(parsed)
            except OSError:
                restore_exits(previous)
                raise
            close_connections(previous)
            return {"ok": True, "filename": filename, "message": "分组出口已切换。", "refreshed_providers": []}
        if parsed == current and not refresh_providers:
            # Do not restart proxy connections for a repeated save. Check the
            # live controller before reporting that the current config is in use.
            controller_request("/version")
            return {"ok": True, "filename": filename,
                             "message": "配置未改变，继续使用当前配置。",
                             "refreshed_providers": [], "unchanged": True}
        MIHOMO_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=MIHOMO_DIR, prefix="import-", suffix=".yaml", delete=False) as f:
            f.write(yaml.safe_dump(parsed, allow_unicode=True, sort_keys=False))
            os.chmod(f.name, 0o600)
            temp_path = Path(f.name)
        # Mihomo may remove/download incompatible geodata during -t. Validate
        # against isolated copies so rejected uploads cannot damage live assets.
        validation_dir = tempfile.TemporaryDirectory(prefix="validate-", dir=MIHOMO_DIR)
        validation_root = Path(validation_dir.name)
        resource_paths = {p.relative_to(MIHOMO_DIR) for p in MIHOMO_DIR.iterdir()
                          if p.is_file() and p.suffix.lower() in (".dat", ".mmdb")}
        for provider_key in ("proxy-providers", "rule-providers"):
            for provider in parsed.get(provider_key, {}).values():
                resource_path = Path(provider.get("path", ""))
                if str(resource_path) != "." and not resource_path.is_absolute() and ".." not in resource_path.parts:
                    resource_paths.add(resource_path)
        for resource_path in resource_paths:
            source = MIHOMO_DIR / resource_path
            if source.is_file():
                destination = validation_root / resource_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        candidate = validation_root / egress.RUNTIME_NAME
        egress.render(temp_path, candidate)
        try:
            result = subprocess.run([MIHOMO, "-t", "-d", str(validation_root), "-f", str(candidate)], capture_output=True, text=True, timeout=30,
                                    env={**os.environ, "SAFE_PATHS": str(MIHOMO_DIR.parent.resolve())})
        except subprocess.TimeoutExpired as exc:
            raise ValueError("配置校验超时，可能正在下载 GEOSITE/GEOIP 或规则库；原配置未改变") from exc
        candidate.unlink()
        if result.returncode:
            raise ValueError("Mihomo 拒绝了该配置，原配置未改变")
        if MIHOMO_CONFIG.read_bytes() != old:
            raise ConfigConflict("The configuration changed during validation. Reopen the editor.")
        backup_dir = MIHOMO_DIR / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = backup_dir / f"config-{stamp}.yaml"
        if MIHOMO_CONFIG.exists():
            shutil.copy2(MIHOMO_CONFIG, backup)
        changed_resources = {}
        stale_caches = set()
        previous_exits = {}
        new_rule_sets = new_downloads(parsed, current)
        rule_set_files = {}
        try:
            # A reload can reuse a provider's cache even when its URL changed.
            # Save those files too: explicit refresh below may overwrite them.
            for name, provider in parsed.get("proxy-providers", {}).items():
                if provider.get("type") != "http" or not provider.get("path"):
                    continue
                destination = (MIHOMO_DIR / provider["path"]).resolve()
                if not destination.is_relative_to(MIHOMO_DIR.resolve()) or destination == MIHOMO_CONFIG:
                    raise ValueError("节点订阅缓存路径必须位于 Mihomo 数据目录内")
                previous = None
                if destination.is_file():
                    previous = backup_dir / (stamp + "-resources") / destination.relative_to(MIHOMO_DIR)
                    previous.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(destination, previous)
                    previous.chmod(0o600)
                changed_resources[destination] = previous
                if name in refresh_providers:
                    stale_caches.add(destination)
            # Mihomo keeps an existing file for its whole interval, so a rule set with
            # a new link must not take the file of another one for its own.
            kept = {(MIHOMO_DIR / provider["path"]).resolve() for name, provider in (parsed.get("rule-providers") or {}).items()
                    if provider.get("path") and name not in new_rule_sets}
            for name in new_rule_sets:
                provider = parsed["rule-providers"][name]
                destination = (MIHOMO_DIR / provider["path"]).resolve() if provider.get("path") else None
                if destination is None or destination in kept:
                    continue
                previous = saved = None
                if destination.is_file():
                    previous = backup_dir / (stamp + "-resources") / destination.relative_to(MIHOMO_DIR.resolve())
                    previous.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(destination, previous)
                    previous.chmod(0o600)
                    saved = destination.read_bytes()
                changed_resources[destination] = previous
                content = first_contents(provider, (current.get("rule-providers") or {}).get(name) or {}, saved)
                if content is None:
                    stale_caches.add(destination)
                else:
                    rule_set_files[destination] = content
            for resource in validation_root.rglob("*"):
                if not resource.is_file() or resource.suffix.lower() in (".db", ".sqlite"):
                    continue
                relative = resource.relative_to(validation_root)
                destination = (MIHOMO_DIR / relative).resolve()
                if destination == MIHOMO_CONFIG or (destination.is_file() and filecmp.cmp(resource, destination, shallow=False)):
                    continue
                previous = None
                if destination.exists():
                    previous = backup_dir / (stamp + "-resources") / relative
                    previous.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(destination, previous)
                    previous.chmod(0o600)
                changed_resources[destination] = previous
                destination.parent.mkdir(parents=True, exist_ok=True)
                resource.chmod(0o600)
                os.replace(resource, destination)
            # Do not initialize the new subscription from the old URL's cache.
            # The rollback snapshots above retain the working copy on failure.
            for destination in stale_caches:
                destination.unlink(missing_ok=True)
            for destination, content in rule_set_files.items():
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
                os.utime(destination, (0, 0))
            os.replace(temp_path, MIHOMO_CONFIG)
            temp_path = None
            # A reload waits for the first download of rule sets without a file.
            controller_request("/configs?force=true", method="PUT", body={"path": str(MIHOMO_CONFIG)},
                               timeout=90 if new_rule_sets else 30)
            refreshed_providers = []
            for name, provider in parsed.get("proxy-providers", {}).items():
                if name not in refresh_providers:
                    continue
                route = "/providers/proxies/" + quote(str(name), safe="")
                try:
                    controller_request(route, method="PUT", timeout=30)
                    active = json.loads(controller_request(route))
                    count = len(active.get("proxies", []))
                    if not count:
                        raise ValueError("订阅没有返回可用节点")
                except Exception as exc:
                    raise ValueError(f"节点订阅 {name} 刷新失败") from exc
                refreshed_providers.append({"name": name, "nodes": count})
            if chosen:
                previous_exits = select_exits(chosen, picked)
        except Exception as exc:
            state.atomic(MIHOMO_CONFIG,old)
            for destination, previous in changed_resources.items():
                if previous is None:
                    destination.unlink(missing_ok=True)
                else:
                    shutil.copy2(previous, destination)
            controller_request("/configs?force=true", method="PUT", body={"path": str(MIHOMO_CONFIG)}, timeout=30)
            restore_exits(previous_exits)
            raise ValueError(f"配置应用或节点订阅刷新失败，已恢复导入前配置：{exc}") from exc
        close_connections(previous_exits)
        message = "配置已应用，变更的节点订阅已刷新。" if refreshed_providers else "配置已应用，沿用现有节点订阅。"
        missing = await_downloads(new_rule_sets)
        if missing:
            message += "以下规则集还没有下载成功，Clash 会自动重试，也可以在分组页手动更新：" + "、".join(missing)
        return {"ok": True, "filename": filename, "message": message,
                "refreshed_providers": refreshed_providers}
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()
        if validation_dir:
            validation_dir.cleanup()
