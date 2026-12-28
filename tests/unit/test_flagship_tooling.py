#!/usr/bin/env python3
"""Automated unit, negative, determinism, and semantic-equivalence tests for
Aurora AOT, Contracts, Shield manifest/audit, Live, Fusion policy, and Showcase."""

from __future__ import annotations

import gzip
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_DIR = REPO_ROOT / "src" / "cli"
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import aot  # noqa: E402
import contracts  # noqa: E402
import live  # noqa: E402
import manifest  # noqa: E402


def test_manifest_units() -> None:
    assert manifest.parse_size_bytes("2MB") == 2_000_000
    assert manifest.parse_size_bytes("512KiB") == 512 * 1024
    assert manifest.parse_duration_ms("5s") == 5000
    assert manifest.parse_duration_ms("250ms") == 250
    for bad in ("0MB", "-5MB", "999GB", "nope"):
        try:
            manifest.parse_size_bytes(bad)
            raise AssertionError(f"expected failure for size {bad}")
        except manifest.ManifestError:
            pass
    for bad in ("0s", "99m", "bad"):
        try:
            manifest.parse_duration_ms(bad)
            raise AssertionError(f"expected failure for duration {bad}")
        except manifest.ManifestError:
            pass
    print("[ok] manifest unit parsing & negative bounds")


def test_contracts_validation_and_codegen() -> None:
    with tempfile.TemporaryDirectory(prefix="aurora_contracts_") as tmp:
        root = Path(tmp)
        cdir = root / "contracts"
        tdir = root / "templates"
        cdir.mkdir()
        tdir.mkdir()

        # Typo diagnostic test ("username" -> "name")
        (cdir / "user.contracts.toml").write_text(
            'schema = 1\n'
            '[types.User]\n'
            'fields.id = { type = "i64", required = true }\n'
            'fields.name = { type = "str", required = true, min_len = 1, max_len = 80 }\n'
            'fields.bio = { type = "Option[str]", required = false, max_len = 240 }\n'
            '[endpoints.get_user]\n'
            'method = "GET"\n'
            'path = "/api/users/:id"\n'
            'params.id = "i64"\n'
            'response = "User"\n',
            encoding="utf-8",
        )
        (tdir / "profile.aurora.html").write_text(
            '@param(User user)\n<h1>{{ user.username }}</h1>\n',
            encoding="utf-8",
        )
        cset, diags = contracts.load_contracts(cdir)
        assert not diags, f"unexpected contract diags: {[d.format() for d in diags]}"
        tdiags = contracts.validate_templates_against_contracts(tdir, cset)
        assert len(tdiags) == 1
        msg = tdiags[0].format()
        assert "username" in msg and "Did you mean 'name'?" in msg, msg
        assert "profile.aurora.html:2:" in msg

        # Secret field leak MUST be rejected in public response DTO
        (cdir / "leak.contracts.toml").write_text(
            'schema = 1\n'
            '[types.BadUser]\n'
            'fields.name = { type = "str", required = true }\n'
            'fields.password_hash = { type = "str", required = true }\n'
            '[endpoints.bad_user]\n'
            'method = "GET"\n'
            'path = "/api/bad"\n'
            'response = "BadUser"\n',
            encoding="utf-8",
        )
        _, leak_diags = contracts.load_contracts(cdir)
        assert any("password_hash" in d.message for d in leak_diags), leak_diags

        # Route param mismatch MUST be rejected
        (cdir / "leak.contracts.toml").write_text(
            'schema = 1\n'
            '[endpoints.bad_param]\n'
            'method = "GET"\n'
            'path = "/api/items/:item_id"\n',
            encoding="utf-8",
        )
        _, param_diags = contracts.load_contracts(cdir)
        assert any(":item_id" in d.message for d in param_diags), param_diags
        (cdir / "leak.contracts.toml").unlink()

        # Determinism of generated outputs
        out1 = root / "gen1"
        out2 = root / "gen2"
        contracts.write_generated_contracts(cset, out1, title="TestAPI")
        contracts.write_generated_contracts(cset, out2, title="TestAPI")
        for fname in ("schema.json", "openapi.json", "client.d.ts", "client.ts", "contracts_gen.artha"):
            assert (out1 / fname).read_bytes() == (out2 / fname).read_bytes(), f"non-deterministic {fname}"
        schema = json.loads((out1 / "schema.json").read_text())
        assert schema["$defs"]["User"]["additionalProperties"] is False
        openapi = json.loads((out1 / "openapi.json").read_text())
        assert openapi["openapi"] == "3.1.0"
        assert "/api/users/{id}" in openapi["paths"]
        assert "validate_user_name" in (out1 / "contracts_gen.artha").read_text()
    print("[ok] contracts validation, Levenshtein diagnostics, secret blocking & deterministic codegen")


def test_aot_safety_cache_and_equivalence() -> None:
    # Semantic equivalence: <pre>, <code>, <textarea>, inline tag spacing, calc(), quoted CSS strings preserved
    raw_html = (
        '<div class="a">\n'
        '  <span>a</span> <span>b</span>\n'
        '  <pre>keep   spaces\n  here</pre>\n'
        '  <textarea>line1\n  line2</textarea>\n'
        '  <!-- strip -->\n'
        '</div>'
    )
    min_h = aot.minify_html(raw_html)
    assert "<span>a</span> <span>b</span>" in min_h, f"inline space stripped: {min_h!r}"
    assert "keep   spaces\n  here" in min_h
    assert "line1\n  line2" in min_h
    assert "<!-- strip -->" not in min_h
    assert "<div>" not in min_h  # class preserved

    raw_css = '/* comment */\nbody { content: "a   b"; width: calc(100% - 20px); }\n'
    min_c = aot.minify_css(raw_css)
    assert '"a   b"' in min_c
    assert "calc(100% - 20px)" in min_c
    assert "/* comment */" not in min_c

    with tempfile.TemporaryDirectory(prefix="aurora_aot_") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "templates").mkdir()
        (root / "public").mkdir()
        (root / "public" / "app.css").write_text(raw_css, encoding="utf-8")

        # Equivalent :param shape conflict MUST be caught
        (root / "src" / "main.artha").write_text(
            'r.add_route(METHOD_GET, "/users/:id", 1)\n'
            'r.add_route(METHOD_GET, "/users/:user_id", 2)\n',
            encoding="utf-8",
        )
        _, conflicts, _ = aot.analyze_routes(root / "src")
        assert len(conflicts) == 1, conflicts

        # Static vs param shadow advisory
        (root / "src" / "main.artha").write_text(
            'r.add_route(METHOD_GET, "/users/me", 1)\n'
            'r.add_route(METHOD_GET, "/users/:id", 2)\n',
            encoding="utf-8",
        )
        _, conflicts, shadows = aot.analyze_routes(root / "src")
        assert not conflicts and len(shadows) == 1

        # Private/auth @static MUST be rejected!
        bad_tpl = root / "templates" / "private.aurora.html"
        bad_tpl.write_text("@static\n<p>Welcome session dashboard</p>\n", encoding="utf-8")
        try:
            aot.classify_template(bad_tpl)
            raise AssertionError("private @static template should have been rejected")
        except aot.AotError:
            pass
        bad_tpl.unlink()

        # Unreachable dynamic template pruned; pure @static prerendered; cache hits on 2nd run
        (root / "templates" / "about.aurora.html").write_text("@static\n<h1>About</h1>\n", encoding="utf-8")
        (root / "templates" / "unused.aurora.html").write_text("@param(str x)\n<p>{{ x }}</p>\n", encoding="utf-8")
        out_dir = root / "out"
        cache_dir = root / "cache"
        r1 = aot.run_aot_analysis(root, out_dir, cache_dir, minify=True, embed_assets=True)
        assert r1.static_pages_generated == 1
        assert r1.templates_pruned == 1
        assert r1.cache_misses >= 2
        assert (out_dir / "static_pages" / "about.html").is_file()
        assert (out_dir / "assets_embedded.c").is_file()

        # Verify generated C .rodata embed table compiles with strict C11 warnings
        subprocess.run(
            ["clang", "-O1", "-Wall", "-Wextra", "-Werror", "-std=c11", "-c",
             str(out_dir / "assets_embedded.c"), "-o", str(root / "assets_embedded.o")],
            check=True,
        )

        # Second build MUST hit cache deterministically
        r2 = aot.run_aot_analysis(root, out_dir, cache_dir, minify=True, embed_assets=True)
        assert r2.cache_hits >= 2 and r2.cache_misses == 0
    print("[ok] aot route shape conflicts, shadow check, @static safety, minify equivalence, pruning, cache & .rodata C compile")


def test_live_runtime_and_validator() -> None:
    js_path = REPO_ROOT / "src" / "live" / "aurora-live.js"
    raw = js_path.read_bytes()
    gz = gzip.compress(raw, compresslevel=9)
    assert len(raw) < 4096, f"aurora-live.js too large: {len(raw)} bytes"
    assert len(gz) < 2048, f"aurora-live.js gzip too large: {len(gz)} bytes"
    text = raw.decode("utf-8")
    assert "eval(" not in text and "new Function" not in text
    assert "X-Aurora-CSRF" in text and "X-Aurora-Seq" in text

    # Explicit state ownership contracts (NO variable-name heuristics!):
    # 1. APP_SHARED + visibility="private" MUST fail
    # 2. APP_SHARED + requires_auth=true MUST fail
    # 3. Shorthand string MUST fail
    # 4. Mutating action without CSRF MUST fail
    bad_raw = {
        "live": {
            "state": {
                "alpha": {"scope": "APP_SHARED", "visibility": "private", "mutability": "read_write", "requires_auth": False},
                "beta": {"scope": "APP_SHARED", "visibility": "public", "mutability": "read_only", "requires_auth": True},
                "gamma": "SESSION",
            },
            "actions": {"delete_item": {"id": 10, "mutates": True, "csrf_required": False}},
        }
    }
    _, errs = live.load_live_spec(bad_raw)
    assert len(errs) == 4, errs

    # A public non-auth APP_SHARED variable named `user_count_public` MUST PASS (proves zero name heuristics!).
    good_raw = {
        "live": {
            "state": {
                "user_count_public": {"scope": "APP_SHARED", "visibility": "public", "mutability": "read_only", "requires_auth": False},
                "viewer_cart": {"scope": "SESSION", "visibility": "private", "mutability": "read_write", "requires_auth": False},
            },
            "actions": {"add_item": {"id": 101, "mutates": True, "csrf_required": True, "requires_auth": True}},
        }
    }
    spec, errs = live.load_live_spec(good_raw)
    assert not errs, errs
    code = live.generate_artha_live_dispatch(spec)
    assert "LIVE_ACTION_ADD_ITEM = 101" in code
    assert "live_action_requires_csrf" in code
    assert "live_action_requires_auth" in code
    print(f"[ok] live runtime ({len(raw)} B raw / {len(gz)} B gzip), explicit state contracts & Artha codegen")


def test_showcase_end_to_end_cli() -> None:
    showcase = REPO_ROOT / "examples" / "showcase"
    aurora_py = REPO_ROOT / "src" / "cli" / "aurora.py"
    with tempfile.TemporaryDirectory(prefix="aurora_showcase_out_") as tmp:
        td = Path(tmp)
        for cmd in (
            [sys.executable, str(aurora_py), "contracts", "check", str(showcase)],
            [sys.executable, str(aurora_py), "contracts", "generate", str(showcase), "--out", str(td / "contracts")],
            [sys.executable, str(aurora_py), "aot", str(showcase), "--out", str(td / "aot"), "--embed-assets"],
            [sys.executable, str(aurora_py), "live", "check", str(showcase)],
            [sys.executable, str(aurora_py), "live", "generate", str(showcase), "--out", str(td / "live_gen.artha")],
        ):
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            assert res.returncode == 0, f"cmd failed: {cmd}\nstdout={res.stdout}\nstderr={res.stderr}"

        # Showcase audit must pass cleanly with zero findings and certified_secure == false
        ares = subprocess.run(
            [sys.executable, str(aurora_py), "audit", str(showcase), "--profile=release", "--json"],
            capture_output=True, text=True, check=False,
        )
        assert ares.returncode == 0, f"audit failed: {ares.stdout}\n{ares.stderr}"
        data = json.loads(ares.stdout)
        assert data["findings"] == []
        assert data["certified_secure"] is False
        assert len(data["not_covered"]) >= 3

        # Clean up showcase cache created during test if any
        cdir = showcase / ".aurora-cache"
        if cdir.exists():
            import shutil
            shutil.rmtree(cdir)
    print("[ok] showcase end-to-end CLI (contracts, aot, live, audit JSON)")


def main() -> int:
    test_manifest_units()
    test_contracts_validation_and_codegen()
    test_aot_safety_cache_and_equivalence()
    test_live_runtime_and_validator()
    test_showcase_end_to_end_cli()
    print("\nALL FLAGSHIP TOOLING TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
