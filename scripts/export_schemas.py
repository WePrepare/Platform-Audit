"""Write schemas/<name>.schema.json from the pydantic models (tests fail if they are stale)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Backend"))
from backend_AUDIT.schemas import MODELS  # noqa: E402


def render() -> dict[str, str]:
    return {f"{n}.schema.json": json.dumps(m.model_json_schema(), indent=2, sort_keys=True) + "\n"
            for n, m in MODELS.items()}


if __name__ == "__main__":
    out = ROOT / "schemas"
    for fn, text in render().items():
        (out / fn).write_text(text, encoding="utf-8")
    print(f"wrote {len(MODELS)} schemas")
