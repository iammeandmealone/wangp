"""Guard the tela research doc: verdict + Colab GPU caveats stay documented."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tela_research_doc_present():
    doc = (ROOT / "docs" / "TELA.md").read_text(encoding="utf-8")
    assert "sfumato-ai/tela" in doc
    assert "sm_75" in doc and "T4" in doc          # Colab-arch caveat
    # adapter + stub tests are implemented, but the doc must not claim more
    # than that: no GPU proof yet (steps 1-2 install, step 5 real-GPU run open)
    assert "TelaPipeline" in doc and "not GPU-proven" in doc
    assert "tela pull" in doc and "--vram-budget" in doc
