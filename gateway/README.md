# Niu Gateway 网关容器

Niu Gateway 是本项目的网关桌面。它与 Mihomo（Clash）、MetaCubeXD 面板、AdGuard Home 和 Tailscale 打包在一个 Debian 13 容器中。首页采用可更换壁纸与应用图标，配置、DNS、远程访问、升级和备份集中在设置窗口，支持亮色、暗色和跟随系统。窗口管理基于 [WinBox 0.2.82](https://github.com/nextapps-de/winbox/tree/0.2.82)，静态资源随镜像提供。镜像首次启动不包含代理节点、订阅地址或 Tailscale 登录身份。

## 已安装的软件

| 软件 | 构建版本 / 来源 | 用途 |
| --- | --- | --- |
| Mihomo | `v1.19.33` | Clash 配置、代理转发与网关 DNS |
| MetaCubeXD | `v1.273.1` | 节点选择、测速与代理状态面板 |
| AdGuard Home | `v0.107.79` | DNS 管理、广告过滤与查询记录 |
| AdGuard DNS filter | 锁定的官方规则快照 | 首次启动的基础过滤规则 |
| Tailscale | `1.104.2` | 设备连接与局域网子网路由 |
| Niu Gateway | 本仓库源码 | 网关桌面：配置、账户、桌面链接、主题、升级和备份管理 |
| ttyd | `1.7.7`，构建镜像时从上游源码编译，源码包 SHA256 固定在 Dockerfile | 桌面里的“终端” |
| WinBox / CodeMirror | WinBox `0.2.82`；编辑器版本见随包许可清单 | 桌面窗口与 YAML 编辑 |
| Debian | `13` | 基础系统 |
| Python 3 / PyYAML | Debian 系统软件包 | 网关后台、配置处理与健康检查 |
| Nginx / Supervisor / Tini | Debian 系统软件包 | Web 入口、服务管理和容器启动 |
| OpenSSH Server / Git / GitHub CLI | Debian 系统软件包 | SSH 管理、源码与 GitHub 操作 |
| curl / dnsutils / iproute2 / iptables | Debian 系统软件包 | 连通性检查、DNS 查询、路由和防火墙 |

组件的精确下载地址及 SHA256 见 [`components.lock.json`](components.lock.json)，编辑器依赖见 [`web/assets/editor-licenses.txt`](web/assets/editor-licenses.txt)，安装定义见 [`Dockerfile`](Dockerfile)。APT 软件版本由构建时的软件源决定。开发用 Python、AI CLI 和 MCP 工具位于 [工作站容器](../workstation/README.md)。

## 部署前准备

网关不限定 NAS 或 CPU。Linux、Windows、macOS 的通用 Docker 入口为仓库根目录 `./deploy.sh gateway-portable` / `.\deploy.ps1 -Role gateway-portable`；Linux 可选原生安装。架构、默认 root/root 管理账号、端口和网络边界见[平台安装说明](../docs/platforms.md)。以下本目录 Compose 为 Linux LAN macvlan 专用，需要 Compose 2.33.1+、TUN、iptables 和真实 LAN 接口。

下列命令用于在本目录首次创建独立网关。双容器部署从仓库根目录使用 `./deploy.sh all`；该脚本发现已有容器（包括停止的容器）会退出。已有环境使用 `docker compose start` / `restart`，更换镜像前先按下文备份恢复。

选择局域网内未占用、在 DHCP 分配范围以外的固定地址。配置网段应与物理 LAN 一致；使用独立测试地址验证后再切换原网关地址。以下示例 `192.168.10.2` 是文档地址，请替换为实际网络。

```sh
cp .env.example .env
# 编辑 .env 中的 LAN 地址、上游路由器与物理接口
chmod 600 .env
docker compose config --quiet
docker compose up -d --no-build
docker compose ps
```

首次从源码构建时，先下载锁定版本，再构建本地镜像：

```sh
python3 scripts/fetch-components.py amd64
docker compose build --pull
docker compose up -d --no-build
```

若宿主配置的镜像加速源不可用，可仅对此次构建设置 `GATEWAY_BASE_IMAGE=public.ecr.aws/ubuntu/ubuntu:24.04`，使用 [Canonical 官方 ECR 发布](https://ubuntu.com/docs/oci-registries/oci-how-to/getting-started/)，无需修改宿主的全局镜像源。

下载器从官方来源校验 SHA256，版本与下载来源记录在 `components.lock.json`。Python 下载工具只使用标准库；需安装 `curl`。不带 `--refresh` 时使用锁定版本，同版本同架构的 `seed/` 复用，切换架构时验证下载后替换旧文件。要更新构建用默认组件，应在干净工作副本重新下载并审核新 lock，运行中的服务升级使用设置页。

`.env` 中的主要参数：

| 参数 | 用途 |
| --- | --- |
| `GATEWAY_LAN_ADDRESS` | 网关固定 IPv4/CIDR，例如 `192.168.10.2/24` |
| `GATEWAY_LAN_ROUTER` | 原有主路由器地址，例如 `192.168.10.1` |
| `GATEWAY_PARENT_INTERFACE` | 宿主物理 LAN 接口，例如 `eth0` 或 NAS 的实际接口名 |
| `GATEWAY_HOST_ADDRESS` | 可选，NAS 宿主的 LAN IPv4；经 control bridge 访问它 |
| `GATEWAY_CONTROL_SUBNET` | control bridge 网段，必须避开 LAN、现有 Docker、Tailscale/VPN 路由 |
| `GATEWAY_BRIDGE_ROUTER` | control bridge 网关，必须位于 control subnet 内 |
| `GATEWAY_CONTROL_ADDRESS` | 容器 control bridge 地址，与上述 bridge 网关处于同一网段 |
| `GATEWAY_IMAGE` | 本地镜像标签，默认 `gateway-local:1.0.0` |
| `GATEWAY_BASE_IMAGE` | 构建用 Ubuntu 官方镜像，默认 `ubuntu:24.04` |
| `GATEWAY_ADMIN_PASSWORD` | 全新容器初始网页密码，默认 `root`；已有密码不覆盖 |
| `GATEWAY_CONTAINER_USER` / `GATEWAY_CONTAINER_PASSWORD` | 容器 SSH 账号和密码，默认 `root` / `root`；启动时应用 |

macvlan 使容器拥有独立 LAN 地址，因此不映射宿主的 80/53 端口。uplink 设置 `enable_ipv4: false`，关闭 Docker 自动 IPv4 地址分配，启动脚本在容器内设置固定 LAN 地址及上游默认路由。宿主与 macvlan 容器默认不能直接通信；control bridge 和可选宿主 `/32` 路由解决容器到 NAS 的访问。宿主可经 control 地址打开主页，LAN 用户使用 LAN 地址。宿主防火墙仍须允许需要的 bridge 流量。

默认 LAN 部署允许 251 访问局域网和配对的 Mac。只有主动启用隔离才过滤工作站的内网目标。使用本目录独立 Compose 并启用此功能时，在私有环境文件中将 `GATEWAY_ISOLATED_CLIENTS` 设成对应工作站的 IPv4（多个地址以空格分隔）。网关校验、运行及重载使用派生的运行配置；固定出口失败时拒绝匹配流量，导出的 YAML 保留可编辑规则。受保护来源的 DIRECT 连接不能访问内网目标。详见[出口故障与 LAN 隔离](../docs/workstation-egress.md)。

## 首次设置与日常使用

1. 用局域网浏览器打开 `http://192.168.10.2`，默认管理员密码为 `root`。登录后可在“设置 → 账户与安全”修改，支持 1–256 个字符。`GATEWAY_ADMIN_PASSWORD` 只用于全新容器首次初始化；重启保留已保存的网页密码。删除或重建容器前应备份，并在新容器启动前恢复数据。改密后当前浏览器会话续期，其余旧会话失效。

   容器 SSH 默认账号和密码均为 `root`，可通过 Compose 的 `GATEWAY_CONTAINER_USER` 和 `GATEWAY_CONTAINER_PASSWORD` 修改，重建后应用；SSH 账号设置与网页密码独立。新建容器的 root HOME 位于 `/data/home`，随 `/data` 备份；Linux 原生安装保留宿主 root HOME。GitHub CLI 已安装，使用自己的账号运行 `gh auth login`，凭据保存在容器内部 HOME 中，干净镜像不包含个人登录。

   可信私网可在“设置 → 账户与安全”关闭“登录需要密码”，输入当前密码并保存。关闭后，能访问网页的设备可直接管理网关、Clash 和 AdGuard Home，也可以使用网页终端；SSH 认证独立保留。原网页密码和登录开关保存在容器内部，重启沿用，改密不会改变开关。重新开启仍需当前密码，并使其他旧会话失效。全新容器默认开启密码登录；管理员密码和登录开关均不随配置备份导出或恢复。
2. 从 Dock 或“设置 → 代理配置”打开代理配置。可从当前配置开始，也可在“YAML 配置”中导入 Clash/Mihomo 的 `.yaml` 或 `.yml`（最大 2 MB）。
   - “订阅地址”支持添加、编辑和删除。保存后，各分组和 `🔗 PROXY-RELAY`（机场节点）直接列出合并的订阅节点。订阅先按名称过滤免费、流量、到期、套餐和更新订阅等提示项，再按订阅顺序合并。默认列表中的同名节点只显示一次。可在此修改 `proxy-providers` 的 HTTP(S) 地址。
   - “中转出口”支持多个 HTTP、HTTPS 或 SOCKS5 节点，可修改名称、服务器、端口和认证。HTTP 和 HTTPS 出口必须先经过机场节点，在编辑器中保存时前置代理固定为 `🔗 PROXY-RELAY`；还没有订阅地址时这些出口无法连通。SOCKS5 出口的前置代理默认也是 `🔗 PROXY-RELAY`，可以改为“无”，但分组只能选用先经过机场节点的出口。所有中转出口共用 `🔗 PROXY-RELAY` 当前选择的机场节点。
   - 在“设备出口”中为单个 IP、IP 段或网段选择中转出口，优先于所有分组和规则。同一出口可以绑定多个 IP。新绑定在规则模式下保留内网直连；修改已有共享子规则的出口只影响选中的 IP。
   - 在“分组规则”中为每个分组选择出口，域名可以手动填写，也可以从规则集链接自动获取。“常用分组”可一键添加 Pinterest、YouTube 等分组及其规则集；分组可以改名、开关和删除。详见[设备出口与分组](#设备出口与分组)。
   - “全部规则”可调整匹配条件、策略和顺序。序号属于该规则所在的范围，1 最先匹配；修改共享子规则或规则集会影响所有引用它的规则。
   - “YAML 配置”可直接编辑完整配置，导入或导出 `config.yaml`，其中包含订阅地址和代理凭据。控制器身份、网关监听、本地域名和部署指定的 TUN 接管字段由网关维护。
   - 修改先进入草稿，窗口工具栏会显示“有未应用的更改”。“应用”将草稿写入网关并重载 Mihomo，只改分组出口时直接切换、不重载；“放弃更改”恢复为正在使用的配置。校验或订阅刷新失败时保留原配置。
   - 保存会复用未变化的订阅缓存，只刷新新增、修改或缺少缓存的订阅。全新网关默认直连，`🤖 AI` 初始只有 `🔗 PROXY-RELAY`。手动添加的出口进入 `🤖 AI`，订阅节点进入 `🔗 PROXY-RELAY` 和其他分组。
3. Dock 中的“Clash 面板”在窗口中打开 MetaCubeXD（`/ui/#/proxies`），可选择节点、测速或查看连接；“订阅地址”页也有入口。AdGuard Home 同样在窗口中打开，用于广告过滤与 DNS 管理。窗口工具栏可改在新标签页中打开。这些服务使用主页的管理员会话。
4. Tailscale 在设置中点击“登录并连接”，打开授权页面登录自己的账号。网关根据现有 LAN 地址和前缀自动识别、发布内网子网，同时接收其他设备发布的子网路由，用户无需填写网段或保存路由。已有登录身份也会在后台自动应用此配置；网关 DNS 保持原设置。页面每 4 秒自动更新连接和路由状态，后台每 30 秒校验配置并重试失败项。
   - 页面按状态只显示“登录并连接”“打开授权页面”“连接”或“断开连接”中的一项；“账号操作”中可退出账号。断开连接保留身份，后台不会自动重连。
   - 内网路由生效仍取决于账号侧批准与访问策略。配置了 [Tailscale autoApprovers](https://tailscale.com/docs/features/subnet-routers) 的账号可自动批准；其他账号会显示待批准状态和管理控制台入口。`PrimaryRoutes` 确认本机成为该子网的主路由后显示“子网路由已生效”；该状态不代替远端设备实际连通性验收。远端 Linux 客户端需启用接收子网路由。
   - 设备列表显示每台设备的在线状态、Tailscale 地址、所有者或标签、子网和流量，以及当前连接方式：直连（对端地址）、DERP 中继（中继所在地；自建中继显示 derpMap 中的名称）或空闲。自建 DERP 中继服务器在 [Tailscale 访问控制](https://console.tailscale.com/admin/acls/file)的 `derpMap` 中配置，页面提供入口；设置 `OmitDefaultRegions` 后不再使用官方中继。
   - 自动识别优先使用 `GATEWAY_LAN_ADDRESS` 的实际前缀；未设置时仅检查运行时选定的 LAN 接口，避开 Docker/VPN 接口及 Tailscale 地址。自动配置会替换旧手动发布的非默认网段，保留账号身份及其他服务配置。
5. 添加自己的应用链接：填写名称和 HTTP/HTTPS 地址，默认自动获取网站图标，也可手动选择内置图标；支持其他 LAN IP 和端口；可以编辑、删除和调整顺序。链接默认在桌面的窗口中打开；有些网站禁止被其他页面嵌入，这时勾选“在新标签页打开”。

镜像包含 [AdGuard DNS filter 官方规则](https://github.com/AdguardTeam/AdGuardSDNSFilter)的锁定快照，全新容器首次启动即可加载这份基础过滤规则，无需先联网下载。规则快照随构建版本记录，默认由 AdGuard Home 每 24 小时从官方地址检查更新；可以在 AdGuard Home 原生界面管理过滤列表。离线时继续使用已保存的规则。重启同一容器保留自身规则与配置；重建时需先恢复私有备份，初始化不会覆盖已恢复的规则。

代理配置中的节点、规则和提供者来自用户，导入时保留网关必需的监听、控制认证和 DNS 参数。管理界面提供 HTTP LAN 入口，远程管理建议经 Tailscale 访问；公网反向代理应由部署者提供 HTTPS。

## 桌面与设置窗口

- 页面采用 macOS 风格：顶部菜单栏，底部 Dock，桌面放自定义链接。Dock 默认放控制面板、代理配置、局域网互传、工作站、终端、Clash 面板和 AdGuard Home。它们和自定义链接都在当前页面的窗口中打开，不新开标签页；窗口工具栏可重新载入，或在新标签页中打开。打不开的外部地址（离线，或浏览器尚未信任的自签名证书）会在窗口里提示先在新标签页打开，再重试。网站用 `X-Frame-Options` 或 CSP `frame-ancestors` 禁止被其他页面嵌入时，浏览器只会显示空白；网关在打开窗口时读取这些响应头（只读响应头，不带浏览器的 Cookie），窗口会说明原因，并提供“在新标签页中打开”和“以后都在新标签页打开”。有些网页只能作为独立页面运行：例如 UGOS Pro 等 NAS 的网页桌面会读取上层窗口里的对象，放进其他地址的窗口后脚本出错，同样只剩空白。网关会读取页面自带的内联脚本（最多 256 KB），发现它读取上层窗口时给出同样的说明；这是根据脚本内容的判断，页面其实能用时可选“继续在窗口中显示”。网关页面通过 HTTPS 打开时，HTTP 网站同样只能在新标签页中打开。
- 工作站默认在窗口中打开 `https://工作站地址:6080/`（按部署时的 `WORKSTATION_ADDRESS` 生成，默认 `https://192.168.1.251:6080/`），可在“设置 → 桌面管理”或右键 Dock 中工作站图标的“设置入口地址”中修改 IP、域名、协议和端口。
- “终端”使用开源的 [ttyd](https://github.com/tsl0922/ttyd)，在窗口中打开网关的 root shell（`bash --login`）。ttyd 只监听容器内的 Unix socket，不开放 TCP 端口，局域网和代理端口都无法直接连到它；Nginx 在转发前按网关的登录设置检查会话（开启“登录需要密码”时需要已登录；关闭后与其他页面一样直接可用），WebSocket 必须来自网关页面本身。终端随网关镜像提供：在线更新 Niu Gateway 不会安装它，旧镜像会提示更新镜像；原生安装不内置终端。
- 菜单栏左侧是系统菜单和当前窗口名称；右侧显示可用更新、Tailscale 状态和时间，点击可进入对应设置。系统菜单提供关于、控制面板、代理配置、局域网互传、添加桌面链接、个性化和退出登录；“关于 Niu Gateway”显示版本、访问地址、许可证和 GitHub 开源地址。
- 在桌面空白处右键，可添加链接、刷新桌面、整理图标、按名称排列、打开个性化或控制面板。在图标上右键，可打开、在新标签页中打开、放入程序坞或移到桌面；自定义链接还可编辑或删除。
- 桌面图标可以拖到任意位置，自动对齐网格；拖到 Dock 上会插入到指针所在的位置，从 Dock 拖到桌面会放在松开的位置。网关应用和自定义链接都可以这样移动。聚焦图标后，`Alt + 方向键` 在桌面上移动一格，或在 Dock 里左右移动。“设置 → 桌面管理”可恢复默认布局，那里的上移、下移按钮决定手机主屏的顺序。工作站地址与桌面布局保存在网关内部，刷新、重启或更换浏览器后都会保留，并包含在网页配置备份中。手机可长按图标打开菜单；键盘可按 `Shift+F10` 打开菜单，方向键选择，`Esc` 关闭。
- 窗口支持拖动、自由调整大小、最小化（收进 Dock）和缩放。宽高最大到整个浏览器窗口，浏览器窗口变大后也能继续拉大；下边缘可以拉到 Dock 后面，和 macOS 一样，绿色缩放按钮仍停在 Dock 上方。控制面板首页为“概览”，汇总网关地址与服务状态、Tailscale 连接和可用更新；侧栏可搜索设置，回车打开第一项。窗口较窄时侧栏隐藏，通过工具栏的返回按钮回到列表。
- 手机上是 iOS 式主屏：顶部状态栏，四列图标，底部 Dock 放程序坞里的前 4 个应用，其余的排在主屏最前面；长按图标可放入程序坞或移到桌面。应用全屏打开，左上角关闭后回到主屏。
- “设置 → 账户与安全”中，切换“登录需要密码”后才显示当前密码确认区；“设置 → 备份与恢复”需选择备份文件并勾选确认后才能恢复。
- “个性化”可更换 3 MB 以内的 PNG、JPEG 或 WebP 壁纸，选择填充、适应、拉伸、居中或平铺。点击“应用”后保存到容器内部，刷新页面后保留；“恢复默认”同样需要点击“应用”。
- 保存、导入、账户、链接、个性化和表单校验的反馈统一以通知显示：桌面在右下角 Dock 上方，不遮挡窗口工具栏；手机在顶部。通知可以关闭，悬停或键盘聚焦时暂停自动收起，不会挤动窗口内容。

界面示例：[控制面板概览](../docs/images/gateway-control-panel.jpg)、[暗色模式与 Tailscale 设备](../docs/images/gateway-control-panel-dark.jpg)、[代理配置](../docs/images/gateway-clash-editor.jpg)、[选择出口](../docs/images/gateway-exit-picker.jpg)、[账户与安全](../docs/images/gateway-password-login.jpg)、[手机主屏](../docs/images/gateway-home-mobile.jpg)、[手机尺寸控制面板](../docs/images/gateway-control-panel-mobile.jpg)、[桌面操作提示](../docs/images/gateway-global-toast-desktop.jpg)、[手机尺寸操作提示](../docs/images/gateway-global-toast-mobile.jpg)。手机尺寸截图来自浏览器响应式视口。

窗口、右键菜单、表单、下拉框和确认弹窗随当前外观模式统一切换。浏览器选择本地文件的系统对话框仍由浏览器提供。

## 使用 home.arpa

默认本地域名为 `home.arpa`，主页入口为 `http://home.arpa`，也可以始终使用 IP 地址。客户端必须实际使用本容器作为 DNS：手动设置 DNS 为网关 LAN 地址，或在主路由器 DHCP 中下发该地址，然后更新客户端 DHCP 租约/DNS 缓存。

浏览器或系统自行设置的加密 DNS 可能绕过局域网 DNS，需要让本地域名查询使用网关。只修改 DNS 不会让全部流量自动经过代理；旁路网关客户端还需按既有接入方式将网关指向容器 LAN 地址。默认不接管主路由器 DHCP。

```sh
nslookup home.arpa 192.168.10.2
curl --noproxy '*' http://192.168.10.2/healthz
```

本地域名在 Mihomo 的 hosts、Fake-IP 排除及 AdGuard 重写中配置，返回部署时的 LAN 地址。域名可在设置中修改。`home.dev` 属于浏览器强制 HTTPS 的域名后缀，当前 HTTP 部署默认使用家庭局域网保留域 `home.arpa`。

局域网客户端使用 `网关 IP:7890` 连接 HTTP 或 SOCKS5 代理。“中转出口”里填写的服务器端口由上游代理服务决定。

## 局域网互传

点击 Niu Gateway 桌面的“局域网互传”图标即可进入 `/transfer/`，也可从登录窗口直接进入。局域网设备可免登录上传、下载、新建或删除文件夹、删除文件、清空整个共享区。点击“复制 AI 提示词”即可复制一段可直接发给 AI 的指令，其中包含当前网关的 MCP 地址。支持 Streamable HTTP 且能访问网关的 MCP 客户端连接 `/api/transfer/mcp` 后，可通过 `tools/list` 发现上传、下载、列目录、建删文件夹、删除文件和清空共享区工具。

Linux LAN 部署的配对工作站默认是 251。它可直接打开 `http://网关地址/transfer/`（默认 `http://192.168.1.250/transfer/`），免登录使用文件互传及 MCP。该来源访问网关管理页返回 403。

在互传页点击“共享文档”可编辑、保存和复制同一份纯文本，其他设备打开或刷新后即可读取。正文独立保存在网关 `$DATA_DIR/lan-transfer-document.json`，MCP 客户端可使用 `read_document` 和 `save_document`。

文件位于网关 `$DATA_DIR/lan-transfer/`（容器默认为 `/data/lan-transfer/`），随完整数据目录备份。网页导出的配置备份只包含网关配置。下载作为附件处理，同名上传返回冲突。

## 数据、备份和升级

网关应用状态保存在容器内部 `/data`，包括代理配置、订阅、图标与顺序、壁纸与显示方式、管理员密码散列、会话密钥、Tailscale 设备身份、AdGuard 配置与运行记录、组件历史版本及升级备份。Compose 不设置业务 bind mount 或 volume，Dockerfile 不声明匿名卷。容器可写层存放在宿主 Docker 数据目录；建议宿主将该目录放在 SSD，Compose 不负责迁移宿主存储。

`docker compose restart` 或宿主重启保留同一容器的数据。删除、`down`、强制重建或替换镜像会删除原容器可写层，因此必须先做私有备份，再将数据恢复到新容器后启动。

设置页导出的配置备份包含代理配置/提供者凭据、订阅地址及 Tailscale 身份，是**私密文件**。它不包含全部 AdGuard 查询记录、组件二进制、SSH/GitHub 登录及管理员会话。

### 网关应用状态升级

`/data` 包含网关应用状态；SSH 主机密钥、用户账号和 SSH/GitHub HOME 位于其他目录。以下流程将应用状态迁入新镜像，不代表完整账号与系统迁移。先停止服务并导出 tar 流，避免在宿主目录展开文件时改变数值 UID/GID 或权限：

```sh
set -eu
umask 077
container=$(docker compose ps --all --quiet gateway)
test -n "$container"
private_backup="${HOME}/gateway-private-backups/state-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$private_backup"
docker compose stop gateway
docker cp -a "$container":/data - > "$private_backup/data.tar"
docker inspect "$container" > "$private_backup/container-inspect.json"
tar -tf "$private_backup/data.tar" > /dev/null
(cd "$private_backup" && sha256sum data.tar > data.tar.sha256)
# 仅需备份时可继续使用旧容器：docker compose start gateway
```

确认备份完成后，在 `.env` 中指定并准备好新的镜像。创建新容器但暂不启动，将归档直接恢复到同一父目录：

```bash
set -euo pipefail
(cd "$private_backup" && sha256sum -c data.tar.sha256)
docker compose up --no-start --no-deps --force-recreate gateway
new_container=$(docker compose ps --all --quiet gateway)
test -n "$new_container"
docker cp - "$new_container":/ < "$private_backup/data.tar"
# 启动前核对数值属主与权限；保留 tar 归档内的原始值。
docker cp -a "$new_container":/data - | tar --numeric-owner -tvf -
docker compose start gateway
docker compose ps gateway
```

### 完整私有快照与原版本恢复

需要完整恢复 SSH/GitHub HOME、账号库、主机密钥、系统改动和网关状态时，保存停止容器的私有镜像快照，同时保存运行时定义。该方案恢复原软件版本；升级到新公开镜像时应使用明确的数据迁移流程。以下命令在原部署的 Compose 目录执行：

```sh
set -eu
umask 077
container=$(docker compose ps --all --quiet gateway)
test -n "$container"
gateway_stamp=$(date +%Y%m%d-%H%M%S)
private_backup="${HOME}/gateway-private-backups/full-${gateway_stamp}"
private_image="local/gateway-private:${gateway_stamp}"
mkdir -p "$private_backup"
docker compose stop gateway
docker inspect "$container" > "$private_backup/container-inspect.json"
cp .env "$private_backup/runtime.env"
cp compose.yaml "$private_backup/compose.yaml"
docker commit "$container" "$private_image"
docker image save -o "$private_backup/image.tar" "$private_image"
printf '%s\n' "$private_image" > "$private_backup/image-tag.txt"
(cd "$private_backup" && sha256sum image.tar > image.tar.sha256)
docker compose start gateway
```

恢复时使用原项目名及备份中的网络、环境设置；旧实例应停止。设置 `private_backup` 为备份目录，将 `.env` 中的 **`GATEWAY_IMAGE`** 改为 `image-tag.txt` 中的 **`local/gateway-private:时间戳`**，然后执行：

```sh
set -eu
(cd "$private_backup" && sha256sum -c image.tar.sha256)
docker image load -i "$private_backup/image.tar"
docker compose config --quiet
docker compose up --no-start --no-deps --force-recreate gateway
docker compose start gateway
docker compose ps gateway
```

私有镜像保留容器写入层的 UID/GID 和权限，不包含外部挂载或运行中内存；本项目默认 Compose 没有业务挂载。所有快照、环境设置和 inspect 记录仅用于私有恢复，不上传 Git、GHCR 或公开附件。

备份包含个人身份和凭据，应保留权限并离线妥善保存；需完整容器级回退时，还应私下保存旧镜像和容器定义。恢复旧版本时使用升级前的数据备份，避免只回退镜像而保留已改变的数据。私有容器快照或备份不属于公开镜像、GHCR 或离线分发包。

`data/`、实际 `.env` 和备份仅供本地运行与恢复，不得加入 Dockerfile 复制项、构建允许清单或 `seed/`。`.dockerignore` 使用允许清单，Dockerfile 只复制程序、静态资源与官方干净组件。已有个人容器的导出结果不作为构建材料。

“设置 → 服务升级”检查 Mihomo、AdGuard Home、Tailscale 和面板的官方稳定版本。下载和 SHA256 校验完成后，先备份受影响状态，逐个切换服务并检查实际控制接口，失败恢复旧程序和配置。升级过程会暂时中断对应代理、DNS 或 Tailscale 连接，应从 LAN 操作。升级程序保存在容器内部 `/data/components`，重启后继续使用；重建或替换镜像前，按上述流程备份并恢复 `/data`。组件无官方校验信息时拒绝升级。离线环境中检查或下载更新不可用，既有服务继续运行。

网关后台、Nginx、Python 和 Ubuntu 通过替换镜像升级。升级前保存旧镜像标签及完整私有数据快照；新镜像启动失败时，停止新容器，使用旧镜像创建容器、恢复升级前数据后启动。仅切换镜像无法撤销数据迁移。不要同时启动两个使用同一 LAN 地址或 Tailscale 身份的容器。

## 离线镜像与迁移

构建后导出可离线加载的干净构建镜像（不包含运行容器的个人数据）：

```sh
scripts/export-image.sh ./dist
```

导出脚本需要 Python 3，会先审计保存的镜像全部层和环境元数据，再生成压缩包与校验文件。发现已知个人数据、凭据或不完整镜像时会中止，清理临时文件并保留已有分发包；不会因为镜像标签看起来像公开版本就跳过检查。不要将私有恢复快照作为分发输入。

离线主机加载并校验：

```sh
cd dist
sha256sum -c gateway-local-1.0.0-amd64.tar.gz.sha256
gunzip -c gateway-local-1.0.0-amd64.tar.gz | docker image load
```

将 Compose、`.env.example` 和此说明带到目标主机，创建自己的 `.env`，执行 `docker compose up -d --no-build`。离线机器不需要 `seed/` 或源码来运行已加载镜像。镜像加载本身不配置网络和客户端网关。

源码包使用独立允许清单导出：

```sh
python3 scripts/export-source.py ./dist
# 可选：同时包含已经校验下载的默认组件，省去再次下载组件
python3 scripts/export-source.py ./dist --include-seed
```

默认源码包包含 Dockerfile、Compose、`.env.example`、程序、网页与资源、启动脚本、锁定版本、许可证、构建/导出脚本和后端测试；存在时也包含 `DESIGN.md` 与 `.impeccable/design.json` 两个设计说明文件。它排除 `data/`、实际 `.env`、个人备份、运行日志、截图、设计审查记录、编辑器缓存和整个工作区的其他目录。默认不包含 `seed/`；带 `--include-seed` 的包只额外纳入 `seed/mihomo`、`seed/adguard`、`seed/tailscale`、`seed/panel`、`seed/filters`，这些目录应始终仅保存官方下载器产物。二者均生成 SHA256 校验文件。

源码包中没有 Ubuntu 基础镜像和 apt 软件包缓存，因此包含 `seed/` 也不表示能够完全离线重新构建。完全离线运行应使用前述 `docker image save` 镜像包。交付前还需审核实际归档内容与镜像各层，允许清单不能代替凭据检查。

迁移已有网关时，应保留旧容器定义、镜像及数据，用全新容器和不冲突的 IP 完成全新启动、网页、DNS、代理、去广告与 Tailscale 验证。私有迁移只复制所需配置/身份到新容器内部 `/data`；保持原始数据完整。验证通过后停止旧容器再接替原地址，失败则停止新容器、恢复旧容器及原始数据。不要从现有个人容器 `docker commit` 生成分发镜像，也不要将私人迁移备份混入离线包。

## 验证边界

`docker compose config` 只验证 Compose 结构，容器 healthy 只表示内置探针通过。正式接替网关前还应在真实客户端验证主页交互、DNS 实际回答、国内直连/代理分流、广告拦截、NAS 访问、Tailscale 双向访问及升级回滚。发行包实际验收状态见随交付的测试记录；未执行项目应明确记录 NOT RUN。

组件来源及许可证见 [NOTICE](NOTICE)，对应版本许可证原文在 `licenses/`，随镜像放在 `/opt/gateway/licenses`。公开镜像由 [GitHub Actions](https://github.com/crazyniu/ai-workstation/actions/workflows/images.yml) 构建并验证，发布来源以提交标签和镜像摘要为准。


### 设备出口与分组

**设备出口** 给来源范围指定中转出口和备注，优先于所有分组和规则。范围支持起止地址、CIDR 和单个 IP；一个范围可由多个 CIDR 组成，编辑器按一条绑定展示。范围重叠时按配置顺序首次命中，新绑定排在最前，但在它包含的更小范围之后。YAML 里有规则排在设备出口前面时，页面会提示，并可一键移到最前。网段内保留子规则已有的直连和拒绝例外，剩余流量经指定出口；其他设备按分组访问网站。

**分组规则** 中每个分组的出口列表与 Clash 面板一致：

| 出口 | 含义 |
| --- | --- |
| 自动选择 | `⚡ AUTO` 测速并使用最快的机场节点；配置中没有这个分组时，首次选用会新建 |
| 中转出口（机场 + 中转） | 先连接机场节点，再从中转出口访问互联网；可同时选择机场节点，所有中转出口共用这个选择 |
| 机场节点 | 直接使用订阅中的某个节点，旁边是最近一次测速的延迟 |
| 其他 | 跟随 `🔗 PROXY-RELAY` 或 `🤖 AI` 的选择，或者直连 |

页面显示 Clash 正在使用的出口，在 Clash 面板中切换后这里也会更新。选好后点击 **应用**：只改出口时直接切换，不重载 Mihomo，并断开这个分组的旧连接，让新出口立即生效。选择同时保存在配置的 `default-selected` 中。选中的节点已不在订阅里时拒绝应用，原配置不变。

`🤖 AI` 以前叫 `🤖 PROXY`。打开旧配置时自动改名并保留当前出口，点击 **应用** 后生效；应用之前旧名称继续有效。它只列出手动添加的出口和 `🔗 PROXY-RELAY`。没有 emoji 的分组名称可以一键补上。

分组的域名有两个来源：

- **手动添加**：每行一个，可以粘贴网址。
- **从链接添加**：每行一个链接，或直接粘贴 Clash 的 `rule-providers` 片段，支持 `.list`、`.txt`、`.yaml` 和 `.mrs`，GitHub 的文件页面会换成原始文件。类型（域名、IP 网段、混合规则）按内容识别，也可以手动选择。Mihomo 把规则集下载到 `ruleset/` 并定期更新，默认每 24 小时；可以立即更新、更换链接或移除。新规则集在后台下载，应用配置时不会因为链接没有响应而中断网络，尚未下载成功的会在应用后提示。

新规则排在分组已有的规则之后，并在 `geolocation-!cn`、`gfw`、`cn` 等通用规则集以及 GEOIP、MATCH 之前；已有规则覆盖手动添加的域名时，排到那条规则之前。分组页列出这个分组的域名，包括已经下载的规则集。订阅域名的修改与排除保存在本地配置，原规则集继续更新。分组可以分别开关：关闭后其分流规则改走当前 MATCH 目标，重新开启会恢复原目标。“全部规则”页展示常用类型，完整配置可在“YAML 配置”中查看。修改完成后点击工具栏的 **应用**。

### Niu Gateway 在线升级

从控制面板打开 **服务升级 → Niu Gateway**。页面读取本项目的稳定 GitHub Release，展示当前版本、最新版本和发布说明；更新窗口按 Markdown 显示发布说明，链接在新标签页打开。确认后下载并核对 SHA-256，在当前容器内切换管理网页和 Python API。网络服务、私有配置和桌面会话继续运行。管理 API 启动失败会切回上一版。

维护者从已合并的 main 提交推送形如 `gateway-web-v1.0.0` 的标签。GitHub 工作流将已跟踪的 `gateway/app` 与 `gateway/web` 打包为 `gateway-web.tar.gz` 并发布 Release。网络运行脚本和容器基础软件不属于此包。
