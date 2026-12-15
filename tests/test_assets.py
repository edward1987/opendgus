"""ICL, font, and CRC checks with an optional comparison to local DGUS sources."""

import pytest

from asset_checks import DECOMPILE, check_assets, check_vendor_assets


def test_asset_checks(tmp_path):
    check_assets(tmp_path / "sample.icl")


@pytest.mark.skipif(not DECOMPILE.exists(), reason="needs local decompiled DGUS sources (vendor/)")
def test_assets_against_vendor_sources():
    check_vendor_assets(DECOMPILE)
