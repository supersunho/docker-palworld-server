# Contributing to Palworld Dedicated Server

Thank you for your interest in contributing! This project provides a
Palworld dedicated server with FEX emulation for ARM64.

## Development Setup

### Prerequisites

- Docker
- Python 3.11+ (CI tests Python 3.11 and 3.12; the runtime image uses Python 3.12)
- Make (optional)

### Local Development

```bash
# Clone the repository
git clone https://github.com/supersunho/docker-palworld-server.git
cd docker-palworld-server

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install runtime and development dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Run tests with coverage (75% threshold for src)
pytest --cov=src --cov-report=term-missing --cov-fail-under=75
```

### Quality Checks

The project uses Black (line length 100), Flake8, and mypy. Run the checks
before submitting a pull request:

```bash
make fmtcheck   # black --check
make lint       # flake8
make typecheck  # mypy
```

CI enforces Flake8 and the coverage threshold; keep Black and mypy clean as
well. Pre-commit hooks are configured in `.pre-commit-config.yaml`.

### Docker Build

```bash
# Build the ARM64 image
docker buildx build --platform linux/arm64 -t palworld-server:dev .

# Run the container
docker run -d --name palworld-dev \
  -p 8211:8211/udp \
  -p 127.0.0.1:8212:8212/tcp \
  -e ADMIN_PASSWORD=YOUR_ADMIN_PASSWORD \
  -v palworld-data:/home/steam/palworld_server \
  palworld-server:dev
```

## Project Structure

```
.
├── .github/workflows/       # CI and release workflows
├── charts/                  # Helm chart for Kubernetes
├── config/                  # Default YAML and INI templates
├── docker/                  # Container runtime files
│   ├── entrypoint.sh        # Container entrypoint
│   └── supervisor/          # Supervisor configuration
├── scripts/                 # Utility and healthcheck scripts
├── src/                     # Python source code
│   ├── backup/              # Backup manager and restore CLI
│   ├── clients/             # API/RCON/SteamCMD clients
│   ├── config/              # Configuration classes
│   ├── managers/            # Business logic managers
│   ├── monitoring/          # Monitoring and metrics
│   ├── notifications/       # Discord notifications
│   ├── protocols/           # Abstract interfaces
│   └── utils/               # Utilities
└── tests/                   # Test suite (pytest)
```

## Pull Request Process

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/my-feature`
3. Make your changes
4. Run the test suite and quality checks: `pytest`, `make fmtcheck`, `make lint`, `make typecheck`
5. Ensure all tests pass
6. Submit a pull request

### Commit Guidelines

- Use conventional commits: `feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `ci:`
- Keep commits focused on a single change
- Reference issues where applicable

## Code Style

- Follow PEP 8 and Black formatting with a line length of 100
- Use type hints for all function signatures
- Write docstrings for public interfaces
- Keep functions focused and single-purpose

## Testing

- All new features should include tests
- Run `pytest` before submitting a PR
- The project enforces a minimum coverage threshold of 75% for `src`
- Use the configured pytest markers (`unit`, `integration`, `slow`) where appropriate

## Questions?

Open an issue for questions or discussions.
