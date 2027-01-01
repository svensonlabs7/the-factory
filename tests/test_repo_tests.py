"""Which source maps factory/intake/repo_tests.py says a web build ships."""
import pytest

from factory.intake import repo_tests

SOURCE = '{"version":3,"sources":["a.ts"],"sourcesContent":[null, "", "const a = 1"]}'


def build(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return repo_tests.source_maps(root)


@pytest.mark.parametrize("files, found", [
    ({"dist/index.html": "", "dist/assets/js/app.js.map": SOURCE}, ["dist/assets/js/app.js.map"]),
    ({"web/.next/static/chunks/a.js.map": '{"sections":[{"map":' + SOURCE + "}]}"}, ["web/.next/static/chunks/a.js.map"]),
    ({"build/client/assets/a.mjs.map": SOURCE}, ["build/client/assets/a.mjs.map"]),
    ({"index.html": "", "dist-server/main.js.map": SOURCE}, []),  # Vite's root page does not make a server build public
    ({".next/server/page.js.map": SOURCE, ".next/dev/static/a.js.map": SOURCE}, []),  # never served in production
    ({"dist/index.html": "", "dist/a.js.map": '{"sources":["a.ts"],"sourcesContent":[null,""]}', "dist/b.js.map": "{}"}, []),
    ({"dist/index.html": "", "dist/node_modules/x/a.js.map": SOURCE}, []),
])
def test_only_maps_with_source_in_served_folders_are_found(tmp_path, files, found):
    assert build(tmp_path, files) == found


def test_a_link_or_an_oversized_map_is_never_read(tmp_path, monkeypatch):
    (tmp_path / "host.map").write_text(SOURCE)
    work = tmp_path / "work"
    (work / "dist").mkdir(parents=True)
    (work / "dist/a.js.map").symlink_to(tmp_path / "host.map")
    monkeypatch.setattr(repo_tests, "MAP_LIMIT", len(SOURCE) - 1)
    assert build(work, {"dist/index.html": "", "dist/b.js.map": SOURCE}) == []


def test_maps_block_a_passing_run_and_their_names_cannot_forge_markdown():
    text = repo_tests.review(0, "ok", False, ["dist/a\n**PASS**.js.map"])
    assert text.endswith("**BLOCK**") and "**PASS**" not in text
    assert repo_tests.review(0, "ok", False).endswith("**PASS**")
