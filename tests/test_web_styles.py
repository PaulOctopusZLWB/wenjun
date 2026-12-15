# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from pathlib import Path


def test_web_styles_define_responsive_breakpoints() -> None:
    css = Path("web/src/styles.css").read_text(encoding="utf-8")

    # The tabbed workspace lays out each page with multi-column grids that must collapse to a
    # single column on narrow screens. Assert the responsive breakpoints + the collapse rule.
    assert "@media (max-width: 900px)" in css
    assert "@media (max-width: 700px)" in css
    assert "grid-template-columns: 1fr" in css


def test_voiceprint_select_toolbar_stays_accessible_in_short_viewports() -> None:
    css = Path("web/src/styles.css").read_text(encoding="utf-8")

    assert "grid-template-rows: auto minmax(220px, 1fr) auto" in css
    # Candidates must remain reachable above the canvas rather than being
    # clipped by the stage. Pointer/selection behavior is covered in VoiceprintMap.test.tsx.
    assert "grid-template-rows: auto auto minmax(220px, 1fr) auto; overflow-y: auto;" in css
    assert ".voiceprint-map.has-select-toolbar .vmap-stage { grid-row: 3; }" in css
    assert ".vmap-select-toolbar .ui-select" in css
    assert ".vmap-select-toolbar {\n  position: relative;" in css
    assert ".speakers-main-proj > .speakers-map .vmap-stage { height: auto; min-height: 220px; }" in css
    assert ".vmap-legend-wrap { grid-row: 3; min-height: 0; max-height: 150px; overflow-y: auto; }" in css


def test_voiceprint_compact_workflow_keeps_touch_height() -> None:
    css = Path("web/src/styles.css").read_text(encoding="utf-8")

    assert ".voiceprint-workflow-rail" in css
    assert "min-height: calc(var(--control-h-sm) + var(--s3) * 2)" in css
    assert "overflow-x: auto; overflow-y: hidden" in css
