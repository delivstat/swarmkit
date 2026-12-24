"""The dots seed script must reach the shell with its variables intact."""

from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[3] / "reference/apps/dots/docker-compose.yml"


def test_seed_script_escapes_every_dollar() -> None:
    """Compose blanks a lone `$sub`, so the loop copies the whole author workspace."""
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    script = services["seed"]["command"][-1]

    assert "$" not in script.replace("$$", "")
