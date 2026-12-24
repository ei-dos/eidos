"""Repository-local immutable artifact locations, independent of module depth."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ONTOLOGY_CATALOG_ROOT = PROJECT_ROOT / "docs" / "ontology" / "base-meanings"
UI_ASSET_DIRECTORY = PROJECT_ROOT / "frontend" / "dist"
