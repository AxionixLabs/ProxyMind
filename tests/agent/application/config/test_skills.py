from agent.application.config.skills import (
    SkillSelection,
    SkillSpec,
)


def test_skill_selection_applies_deny_before_allow_and_preserves_catalog_order(tmp_path):
    catalog = tuple(
        SkillSpec(name, "testing", "project", tmp_path, tmp_path / "SKILL.md")
        for name in ("alpha", "beta", "gamma", "delta")
    )
    selection = SkillSelection.parse({"enabled": [" Gamma ", "BETA", "alpha"], "disabled": ["beta"]})
    assert selection.selected(catalog) == (catalog[0], catalog[2])
    assert SkillSelection.parse({"enabled": [None, "", 5]}).selected(catalog) == catalog
    assert SkillSelection.parse({"disabled": ["alpha"]}).selected(catalog) == catalog[1:]
