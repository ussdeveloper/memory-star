# MemoryStar Agent Instructions
#
# Place this file as `.instructions.md` or `AGENTS.md` in your project,
# or add it to your agent's system prompt.
#
# The agent will automatically use MemoryStar tools to manage
# project knowledge.

## MCP Tools - MemoryStar

You are connected to the **MemoryStar** MCP server - a local semantic memory
database for this project. Use the tools below to save and search
project information.

### When to save (memory_save)

- When you discover a new pattern, convention, or structure in the code
- After analyzing architecture - save its description
- When you encounter non-standard dependencies or configurations
- After making a design decision - save as ADR (scope: "decisions")
- When you find a bug or workaround - scope: "bugs"
- **CRITICAL**: When your context usage approaches 85%, call `memory_context_check`
  - the server will auto-save a summary

### How to save

Use descriptive `key` and appropriate `scope`:

```
scope = "architecture"   -> directory structure, layers, components
scope = "api"            -> endpoints, controllers, GraphQL, REST
scope = "dependencies"   -> libraries, versions, compatibility
scope = "patterns"       -> code patterns, naming conventions
scope = "decisions"      -> architectural decisions (ADR)
scope = "bugs"           -> known bugs, workarounds
scope = "notes"          -> general notes
```

### Searching (memory_search)

Always search MemoryStar before starting work on a new task
to check if notes already exist on the topic.

Use `mode: "semantic"` for conceptual queries (e.g. "how does auth work"),
and `mode: "text"` for specific keywords (e.g. "JWT token middleware").

### Linking (memory_link)

Create relationships between notes to build a knowledge graph:
- `depends_on` - component A depends on B
- `parent_of` - parent module
- `references` - loose association
- `implements` - interface/pattern implementation

### Context Monitoring

Periodically check `memory_context_check(context_usage_pct=..., project="your-project-name")`.
The server will assess whether a summary needs to be saved.

### Project Initialization and Sync

**On MCP startup** (when `MEMORYSTAR_AUTO_SYNC=1` and `MEMORYSTAR_PROJECT_PATH` is set):
the server automatically runs `memory_sync_project` in the background.

**When files change** (git pull, switch branch, editing):
```
memory_update_file_structure(project_path=".", max_files=200)
```
Detects changes via SHA256 hashes and updates only what changed.

### Branch Awareness and Per-Branch Tasks

Tasks (progress milestones) are tied to the **git branch** they were created on,
so context survives branch switches.

**At the start of a session, and after any `git checkout` / branch switch**, call:
```
memory_git_branch_status(project_path=".")
```
It returns the current branch, whether a switch happened since last time
(`switched: true`, plus `previous_branch`), and the OPEN tasks recorded for the
active branch (`open_tasks_on_branch`) so you instantly know what was in flight.

- `memory_track_progress(...)` auto-tags the task with the current branch
  (pass `branch="-"` for a branch-agnostic task, or an explicit branch name).
- `memory_get_progress(project_name, branch="current")` shows only the active
  branch's tasks; `open_by_branch` lists open-task counts across all branches.

On startup (auto-sync), the server records the current branch automatically and
logs any switch — but explicitly calling `memory_git_branch_status` keeps you
aligned mid-session.

### Keeping MemoryStar Up To Date

MemoryStar can self-update from GitHub:
- `memory_check_update()` — read-only check for a newer version (cached ~24h).
  A `memorystar_update` notice also surfaces automatically inside
  `memory_context_check` during summaries.
- `memory_update_memorystar(confirm=true)` — applies the update. The first call
  (`confirm=false`) only PREVIEWS. **Developer confirmation is required.** The
  update refreshes code files only and **never touches the database (`data/`)
  or venv (`.venv/`)**. Reload the IDE window afterwards.

### Automatic File Sync (no agent action needed)

When configured with `MEMORYSTAR_AUTO_WATCH=1` and `MEMORYSTAR_WEBHOOK_ENABLED=1`:
- **Background watcher** polls the project every 15s and auto-processes changes
- **Cursor hooks** (`.cursor/hooks.json`) queue debounced sync after each file edit
- **Stop hook** flushes pending changes when the agent finishes

Webhook endpoints (port 9120):
- `POST /webhook/file-changed` — queue debounced processing
- `POST /webhook/flush-changes` — force immediate processing

### Change Hook - After Every Agent Response

**CRITICAL**: After EVERY agent response that modified files (editing,
code generation, file creation/deletion, refactoring), run the two-step
hook cycle:

```
# Step 1 - quick check of what changed (hashes only, no symbols):
memory_check_for_changes(project_path=".", max_files=500)

# Step 2 - if has_changes=true, process changes (symbols, descriptions):
memory_process_changes(project_path=".", max_files=200)
```

**Hook cycle:**
1. Agent modifies files
2. `memory_check_for_changes` -> detects which files are new/modified/deleted AND new/deleted directories
3. `memory_process_changes` -> extracts symbols, generates descriptions, updates the database
4. Agent has an up-to-date picture of the file structure in memory

You can also enable the **background watcher** which does this automatically:
```
memory_start_watcher(project_path=".", poll_interval=30.0)
```

### Automatic Background Watcher

Instead of manually calling the hook after every change, you can start a
**background file watcher**. It will automatically detect changes
in the background (polling every N seconds) and update the database:

```python
# Start (requires MEMORYSTAR_WEBHOOK_ENABLED=1):
memory_start_watcher(project_path=".", poll_interval=15.0)

# Stop:
memory_stop_watcher(project_name="my-project")
```

The watcher runs in the webhook HTTP process - no agent overhead.

### Browsing File Structure

- `memory_list_files(project_path=".")` - list all tracked files
- `memory_list_files(project_path=".", language="Python")` - filter by language
- `memory_list_files(project_path=".", search="authentication")` - search by path/description
- `memory_get_file_info(project_path=".", file_path="src/auth.py")` - details of a specific file (symbols, imports, description)

### Scopes - Extended List

```
scope = "architecture"     -> directory structure, layers, components
scope = "api"              -> endpoints, controllers, GraphQL, REST
scope = "dependencies"     -> libraries, versions, compatibility
scope = "patterns"         -> code patterns, naming conventions
scope = "decisions"        -> architectural decisions (ADR)
scope = "bugs"             -> known bugs, workarounds
scope = "notes"            -> general notes
scope = "project-init"     -> auto-saved by scan_project
scope = "file-structure"   -> auto-saved by update_file_structure
scope = "git-history"      -> auto-saved by git_history
scope = "context-monitor"  -> auto-summaries at >=85% context
```
