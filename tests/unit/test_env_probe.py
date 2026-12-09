"""Unit tests for Steam library parsing and environment tier classification."""

from pathlib import Path

from cs2port.env.probe import parse_steam_libraries, probe_environment


def test_parse_steam_libraries(tmp_path: Path) -> None:
    lib1 = tmp_path / "SteamMain"
    lib2 = tmp_path / "SteamExtra"
    lib1.mkdir()
    lib2.mkdir()

    vdf = tmp_path / "libraryfolders.vdf"
    vdf.write_text(
        '"libraryfolders"\n{\n'
        f'  "0"\n  {{\n    "path"\t"{str(lib1).replace(chr(92), chr(92) * 2)}"\n  }}\n'
        f'  "1"\n  {{\n    "path"\t"{str(lib2).replace(chr(92), chr(92) * 2)}"\n  }}\n'
        '  "2"\n  {\n    "path"\t"Z:\\\\NonExistentLibrary"\n  }\n'
        "}\n",
        encoding="utf-8",
    )

    libs = parse_steam_libraries(vdf)
    assert [p.resolve() for p in libs] == [lib1.resolve(), lib2.resolve()]


def test_probe_environment_tiers(tmp_path: Path) -> None:
    steam_root = tmp_path / "Steam"
    csgo_dir = steam_root / "steamapps" / "common" / "Counter-Strike Global Offensive"
    (steam_root / "steamapps").mkdir(parents=True)
    (steam_root / "steamapps" / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{"0"{{"path" "{str(steam_root).replace(chr(92), chr(92) * 2)}"}}}}\n',
        encoding="utf-8",
    )

    # Tier 1: no CS2 installed
    r1 = probe_environment(steam_path_override=steam_root)
    assert r1.tier == "tier1_offline"

    # Tier 2: CS2 + Workshop Tools installed, no CS:GO Legacy
    (csgo_dir / "game" / "csgo").mkdir(parents=True)
    (csgo_dir / "game" / "bin" / "win64").mkdir(parents=True)
    (csgo_dir / "game" / "csgo" / "pak01_dir.vpk").write_bytes(b"vpk")
    (csgo_dir / "game" / "bin" / "win64" / "resourcecompiler.exe").write_bytes(b"exe")
    r2 = probe_environment(steam_path_override=steam_root)
    assert r2.tier == "tier2_cs2_mapped"
    assert r2.cs2_resourcecompiler is not None

    # Tier 3: CS:GO Legacy VPK + CS:S / HL2 VPKs also present
    (csgo_dir / "csgo").mkdir(parents=True)
    (csgo_dir / "csgo" / "pak01_dir.vpk").write_bytes(b"vpk")
    css_dir = steam_root / "steamapps" / "common" / "Counter-Strike Source"
    (css_dir / "cstrike").mkdir(parents=True)
    (css_dir / "hl2").mkdir(parents=True)
    (css_dir / "cstrike" / "cstrike_pak_dir.vpk").write_bytes(b"vpk")
    (css_dir / "hl2" / "hl2_textures_dir.vpk").write_bytes(b"vpk")
    (css_dir / "hl2" / "hl2_misc_dir.vpk").write_bytes(b"vpk")
    r3 = probe_environment(steam_path_override=steam_root)
    assert r3.tier == "tier3_full_legacy"
    assert r3.csgo_pak01_vpk is not None
    assert len(r3.s1_extra_vpks) == 3
    all_vpks = [p.name for p in r3.all_s1_vpk_paths()]
    assert all_vpks == [
        "pak01_dir.vpk",
        "cstrike_pak_dir.vpk",
        "hl2_textures_dir.vpk",
        "hl2_misc_dir.vpk",
    ]
