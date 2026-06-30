// MemoryStar UI — status bar + editor toolbar → open dashboard in an editor tab.
const vscode = require('vscode');
const fs = require('fs');
const path = require('path');

/** @type {vscode.StatusBarItem | null} */
let statusItem = null;

function getWorkspaceRoot() {
  const folders = vscode.workspace.workspaceFolders;
  return folders && folders.length ? folders[0].uri.fsPath : null;
}

function readJson(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, 'utf8'));
  } catch {
    return null;
  }
}

function resolveUiPort(root) {
  const runtime = readJson(path.join(root, '.memorystar', 'runtime.json'));
  if (runtime && runtime.ui_port) {
    const p = parseInt(String(runtime.ui_port), 10);
    if (p > 0) return p;
  }

  for (const rel of ['.cursor/mcp.json', '.vscode/mcp.json']) {
    const mcp = readJson(path.join(root, rel));
    if (!mcp) continue;
    const server = (mcp.mcpServers && mcp.mcpServers.memorystar) ||
      (mcp.servers && mcp.servers.memorystar);
    const envPort = server && server.env && server.env.MEMORYSTAR_UI_PORT;
    if (envPort) {
      const p = parseInt(String(envPort), 10);
      if (p > 0) return p;
    }
  }

  return 7988;
}

function refreshStatusBar() {
  if (!statusItem) return;
  const root = getWorkspaceRoot();
  if (!root) {
    statusItem.hide();
    return;
  }
  const port = resolveUiPort(root);
  const installed = fs.existsSync(path.join(root, '.memorystar', 'server.py'));
  statusItem.text = installed ? `$(star-full) MemoryStar :${port}` : '$(star-full) MemoryStar';
  statusItem.tooltip = `Open MemoryStar UI\nhttp://127.0.0.1:${port}/`;
  statusItem.show();
}

async function openUI() {
  const root = getWorkspaceRoot();
  if (!root) {
    vscode.window.showWarningMessage('MemoryStar: open a project folder first.');
    return;
  }

  const port = resolveUiPort(root);
  const url = `http://127.0.0.1:${port}/`;

  try {
    await vscode.commands.executeCommand('simpleBrowser.show', url);
    return;
  } catch {
    // Simple Browser unavailable — open embedded webview tab.
  }

  const panel = vscode.window.createWebviewPanel(
    'memorystarUI',
    'MemoryStar',
    vscode.ViewColumn.One,
    { retainContextWhenHidden: true, enableScripts: false }
  );
  panel.webview.html = `<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<style>html,body{margin:0;padding:0;height:100%;overflow:hidden;background:#1e1e1e}</style>
</head><body>
<iframe src="${url}" style="width:100%;height:100vh;border:none" title="MemoryStar"></iframe>
</body></html>`;
}

/**
 * @param {vscode.ExtensionContext} context
 */
function activate(context) {
  statusItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 90);
  statusItem.command = 'memorystar.openUI';
  refreshStatusBar();

  context.subscriptions.push(statusItem);
  context.subscriptions.push(
    vscode.commands.registerCommand('memorystar.openUI', openUI)
  );
  context.subscriptions.push(
    vscode.workspace.onDidChangeWorkspaceFolders(refreshStatusBar)
  );
  context.subscriptions.push(
    vscode.workspace.createFileSystemWatcher('**/.memorystar/runtime.json').onDidChange(refreshStatusBar)
  );
  context.subscriptions.push(
    vscode.workspace.createFileSystemWatcher('**/.cursor/mcp.json').onDidChange(refreshStatusBar)
  );
}

function deactivate() {
  statusItem = null;
}

module.exports = { activate, deactivate };
