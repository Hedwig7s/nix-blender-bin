import base64
import tempfile
import unittest
from pathlib import Path

from scripts.update_blender import (
    BlenderRelease,
    find_latest_linux_release,
    parse_sidecar_sha256,
    sri_hash,
    update_flake,
)


class BlenderUpdaterTests(unittest.TestCase):
    def test_finds_highest_stable_linux_release(self):
        entries = [
            {
                "blender_version": "5.2.4",
                "download_url": "https://www.blender.org/download/release/Blender5.2/blender-5.2.4-linux-x64.tar.xz/",
            },
            {
                "blender_version": "5.3.0",
                "download_url": "https://www.blender.org/download/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz/",
            },
            {
                "blender_version": "5.4.0",
                "download_url": "https://www.blender.org/download/release/Blender5.4/blender-5.4.0-alpha-linux-x64.tar.xz/",
            },
            {
                "blender_version": "5.3.0",
                "download_url": "https://www.blender.org/download/release/Blender5.3/blender-5.3.0-windows-x64.zip/",
            },
        ]
        version, url = find_latest_linux_release(entries)
        self.assertEqual(version, "5.3.0")
        self.assertEqual(
            url,
            "https://download.blender.org/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz",
        )


    def test_accepts_release_api_entries_with_nested_version_metadata(self):
        entries = [
            {
                "version": {"version": 53, "patch": 0},
                "download_url": "https://download.blender.org/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz",
            }
        ]
        self.assertEqual(find_latest_linux_release(entries)[0], "5.3.0")

    def test_ignores_untrusted_download_hosts(self):
        entries = [
            {
                "blender_version": "99.99.99",
                "download_url": "https://example.invalid/release/Blender99.99/blender-99.99.99-linux-x64.tar.xz",
            }
        ]
        with self.assertRaises(RuntimeError):
            find_latest_linux_release(entries)

    def test_parses_exact_archive_hash_from_sidecar(self):
        sidecar = """
1111111111111111111111111111111111111111111111111111111111111111  blender-5.3.0-windows-x64.zip
abcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcd  blender-5.3.0-linux-x64.tar.xz
"""
        self.assertEqual(
            parse_sidecar_sha256(sidecar, "blender-5.3.0-linux-x64.tar.xz"),
            "abcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcdefabcd",
        )

    def test_converts_sha256_hex_to_nix_sri(self):
        digest = "00" * 32
        expected = "sha256-" + base64.b64encode(bytes.fromhex(digest)).decode("ascii")
        self.assertEqual(sri_hash(digest), expected)

    def test_updates_only_the_generated_block(self):
        initial = '''{
  overlays.default = final: prev: {
    # BEGIN AUTO-GENERATED BLENDER LATEST PACKAGE
    blender_latest = mkBlender { version = "5.0.1"; };
    # END AUTO-GENERATED BLENDER LATEST PACKAGE
    other_package = null;
  };
}
'''
        release = BlenderRelease(
            version="5.3.0",
            url="https://download.blender.org/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz",
            sha256="00" * 32,
        )
        with tempfile.TemporaryDirectory() as directory:
            flake = Path(directory) / "flake.nix"
            flake.write_text(initial, encoding="utf-8")
            self.assertTrue(update_flake(flake, release))
            written = flake.read_text(encoding="utf-8")
            self.assertIn('version = "5.3.0";', written)
            self.assertIn("other_package = null;", written)
            self.assertFalse(update_flake(flake, release))


if __name__ == "__main__":
    unittest.main()
