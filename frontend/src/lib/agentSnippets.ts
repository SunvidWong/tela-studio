export interface AgentSnippet {
  id: string;
  title: string;
  text: string;
}

/** MCP 接入設定片段（純文字說明；token 用 placeholder，不寫入真實值）。 */
export const AGENT_SNIPPETS: AgentSnippet[] = [
  {
    id: 'agent-a',
    title: 'Agent A（Settings → MCP servers，或 Bot 指令）',
    text: `# Agent A Settings → MCP servers 加入一次，所有 agent 共用\nagent-a bot tools add http://127.0.0.1:8000/mcp --name tela-studio\nagent-a mcp list   # 驗證`,
  },
  {
    id: 'agent-b',
    title: 'agent-b（Streamable HTTP 或 REST／OpenAPI）',
    text: `{
  "mcpServers": {
    "tela-studio": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer \${TELA_TOKEN}" }
    }
  }
}`,
  },
  {
    id: 'agent-c',
    title: 'Agent C（config.yaml → mcp_servers）',
    text: `mcp_servers:
  tela-studio:
    url: http://127.0.0.1:8000/mcp
    headers:
      Authorization: Bearer \${TELA_TOKEN}`,
  },
  {
    id: 'claude',
    title: 'Claude Code／Codex（stdio 啟動 tela-studio-mcp）',
    text: `{
  "mcpServers": {
    "tela-studio": {
      "command": "tela-studio-mcp",
      "args": ["--stdio"],
      "env": { "TELA_TOKEN": "\${TELA_TOKEN}" }
    }
  }
}`,
  },
];
