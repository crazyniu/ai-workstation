// Isolated local checks; no GitHub token or Claude/Codex model request.
import { Client } from '/opt/workstation/mcp/node_modules/@modelcontextprotocol/sdk/dist/esm/client/index.js';
import { StdioClientTransport } from '/opt/workstation/mcp/node_modules/@modelcontextprotocol/sdk/dist/esm/client/stdio.js';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

if (process.getuid() === 0) throw new Error('Run MCP checks as dev.');
const directory = await mkdtemp(join(tmpdir(), 'workstation-mcp-check-'));
const marker = 'WORKSTATION_MCP_BROWSER_PASS';
const cases = [
  ['context7', [], []],
  ['playwright', ['--executable-path', '/usr/bin/google-chrome-stable', '--headless', '--isolated', '--sandbox'], [
    ['browser_navigate', { url: `data:text/html,<html><body>${marker}</body></html>` }],
    ['browser_evaluate', { function: '() => document.body.innerText' }, marker],
  ]],
];
if (process.argv.includes('--online')) {
  cases[0][2].push(['resolve-library-id', { libraryName: 'React', query: 'React useState documentation' }]);
}
try {
  for (const [name, args, calls] of cases) {
    const client = new Client({ name: 'workstation-build-smoke', version: '1.0.0' });
    const transport = new StdioClientTransport({
      command: '/usr/local/bin/workstation-mcp', args: [name, ...args], cwd: directory,
      env: { ...process.env, DISPLAY: ':1', LIBGL_ALWAYS_SOFTWARE: '1' },
      stderr: 'inherit',
    });
    try {
      await client.connect(transport);
      const listed = await client.listTools();
      if (!listed.tools.length) throw new Error(`${name}: empty tool list`);
      for (const [tool, arguments_, expected] of calls) {
        const result = await client.callTool({ name: tool, arguments: arguments_ }, undefined, { timeout: 90000 });
        if (result.isError) throw new Error(`${name}/${tool}: ${JSON.stringify(result.content)}`);
        if (expected && !JSON.stringify(result.content).includes(expected)) throw new Error(`${name}/${tool}: expected marker missing`);
      }
      console.log(`PASS ${name}: ${listed.tools.length} tools; ${calls.length} calls`);
    } finally {
      await client.close();
    }
  }
} finally {
  await rm(directory, { recursive: true, force: true });
}
