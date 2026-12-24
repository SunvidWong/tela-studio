export interface AgentSnippet {
  id: string;
  title: string;
  text: string;
}

/** MCP 接入設定片段（純文字說明；token 用 placeholder，不寫入真實值）。 */
export const AGENT_SNIPPETS: AgentSnippet[] = [
  {
    id: 'http',
    title: 'Streamable HTTP（任何支援 MCP 的 agent）',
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
    id: 'yaml',
    title: 'YAML 設定（通用 MCP client）',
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
