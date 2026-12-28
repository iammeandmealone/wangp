"""Guard the tela research doc: verdict + Colab GPU caveats stay documented."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tela_research_doc_present():
    doc = (ROOT / "docs" / "TELA.md").read_text(encoding="utf-8")
    assert "sfumato-ai/tela" in doc
    assert "sm_75" in doc and "T4" in doc          # Colab-arch caveat
    assert "malformed" not in doc.lower() or "not integrated" in doc.lower()
    assert "Nothing here is integrated yet" in doc  # no fake-mode claims
    assert "tela pull" in doc and "--vram-budget" in doc
