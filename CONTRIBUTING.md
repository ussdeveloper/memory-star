# Contributing

Thank you for your interest in MemoryStar.

## Development setup

```bash
git clone https://github.com/ussdeveloper/memory-star.git
cd memory-star
python -m venv .venv
.venv/Scripts/activate          # Windows
# source .venv/bin/activate     # macOS/Linux
pip install -r requirements.txt
```

Copy MCP config from [examples/](examples/README.md), then run:

```bash
python server.py
```

Dashboard: http://127.0.0.1:7988

**Python:** 3.10–3.13 recommended (chromadb/onnxruntime wheels).

## Windows installer build

```powershell
cd dist
.\build.ps1
```

## Pull requests

1. Fork the repository
2. Create a feature branch
3. Keep changes focused and match existing code style
4. Update `CHANGELOG.md` for user-visible changes
5. Open a PR against `main`

## Issues

Use GitHub Issues for bugs and feature requests. Include OS, Python version, IDE (Cursor/VS Code), and steps to reproduce.
