"""FT-08: each install line in the quickstart says whether it works today.

The curl line needs a published release, which does not exist yet. The pip section
names the release wheel instead, which works now, because the PyPI name is not published.
The from-source line works now: scripts/install.sh has the --local and --venv options
(tests/test_install_script.py covers the script itself).
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _quickstart() -> str:
    return re.sub(
        r"\s+", " ", (REPO / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    )


def test_the_curl_line_waits_for_the_release_and_the_pip_section_is_the_wheel() -> None:
    text = _quickstart()
    curl = text.index("### macOS / Linux (one-line)")
    assert "works after the release is published" in text[curl : curl + 200]
    pip = text.index("### Any platform (pip)")
    # RACT is not on PyPI: the pip section says so, names the release wheel, and
    # the wheel line comes before the source install.
    assert "RACT is not on PyPI yet" in text[pip : pip + 200]
    wheel = text.index("releases/download/v", pip)
    assert wheel < text.index("### From source")


def test_the_from_source_line_says_it_works_now_and_its_options_exist() -> None:
    text = _quickstart()
    source = text.index("### From source")
    assert "This works now" in text[source : source + 120]
    script = (REPO / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "--local" in script and "--venv" in script


def test_the_from_source_line_names_the_real_url_and_both_activate_forms() -> None:
    script = (REPO / "scripts" / "install.sh").read_text(encoding="utf-8")
    url = re.search(r'^REPO_URL="([^"]+)"', script, re.M)
    assert url is not None
    quickstart = (REPO / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    assert f"git clone {url.group(1)} RACT" in quickstart
    assert "<repository>" not in quickstart
    assert "source .venv/bin/activate" in quickstart
    assert ".venv" + chr(92) + "Scripts" + chr(92) + "activate" in quickstart
    flat = _quickstart()
    source = flat.index("### From source")
    assert "needs the network" in flat[source : source + 300]
