"""Offline integrity checks for the original community-link registry."""
import json
import re
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).parents[1]
REEL = re.compile(r"https://www\.instagram\.com/reel/[A-Za-z0-9_-]+/")
ORIGINAL_IDS = {
    "DgSUORhv3EB", "DgUavq8x8mN", "DgSXyweTtWK", "DgUAg7eCwBZ", "DgPzIcOvV37",
    "DgULqECx5NE", "DgUZFDWSGZh", "DgSyLkbTK2n", "DgU_TcxN0fj", "DgILITNjOfZ",
    "De4FPAuvB-C", "DgT98O0zbT4", "Dfv0Qc9hBEN", "Dfroplxv5lz", "DgVAA_euR8p",
    "DgUfmp2yKqE", "DgULpUttt8R", "DgUwhxYS8P6", "De1gbrlt4z7",
}


def validate_entries(entries):
    if not isinstance(entries, list) or not entries:
        raise ValueError("coverage entries must be a nonempty list")
    urls = set()
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("coverage entry must be an object")
        url = item.get("url")
        if not isinstance(url, str) or not REEL.fullmatch(url) or url in urls:
            raise ValueError("coverage URL must be unique and canonical")
        urls.add(url)
        if item.get("status") not in ("pending", "verified"):
            raise ValueError("coverage verification status is invalid")
        if item["status"] == "verified":
            for key in ("creator", "topic", "language", "verification_source"):
                if not isinstance(item.get(key), str) or not item[key].strip():
                    raise ValueError(f"verified entry needs {key}")
            if not item["verification_source"].startswith("https://"):
                raise ValueError("verification source must be a public HTTPS URL")
            if type(item.get("discusses_gravitas")) is not bool:
                raise ValueError("verified entry needs a content finding")
            for key in ("publication_date", "verification_date"):
                try:
                    date.fromisoformat(item[key])
                except (KeyError, TypeError, ValueError) as error:
                    raise ValueError(f"verified entry needs a valid {key}") from error
            if item.get("thumbnail_rights") not in ("granted", "not_granted", "unknown"):
                raise ValueError("verified entry needs a thumbnail-rights status")
    return urls


class CommunityRegistryTests(unittest.TestCase):
    def test_registry_preserves_original_links_and_matches_page(self):
        registry = json.loads((ROOT / "community/coverage.json").read_text(encoding="utf-8"))
        self.assertEqual(registry["version"], 1)
        date.fromisoformat(registry["verification_attempt"]["date"])
        urls = validate_entries(registry["entries"])
        self.assertEqual(ORIGINAL_IDS, {url.rstrip("/").split("/")[-1] for url in urls})
        community = (ROOT / "COMMUNITY.md").read_text(encoding="utf-8")
        community_lower = community.lower()
        self.assertIn("original instagram reel links shared with the project", community_lower)
        self.assertNotIn("submitted for review", community_lower)
        self.assertNotIn("reel review", community_lower)
        self.assertNotIn("pending", community_lower)
        page_urls = REEL.findall(community)
        self.assertEqual(len(page_urls), len(set(page_urls)))
        self.assertEqual(set(page_urls), urls)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("[community page](COMMUNITY.md)", readme)
        self.assertIn("Make AI coding agents more reliable.", readme)
        self.assertIn("## Research and project results", readme)
        self.assertIn("Gemini in Antigravity", readme)
        self.assertNotIn("Gemini alone", readme)
        self.assertNotIn("Claude", readme)
        readme_urls = REEL.findall(readme)
        self.assertEqual(readme_urls, [])

    def test_duplicate_and_unsubstantiated_verified_entries_are_rejected(self):
        entry = {"url": "https://www.instagram.com/reel/example/", "status": "pending"}
        with self.assertRaisesRegex(ValueError, "unique"):
            validate_entries([entry, entry])
        with self.assertRaisesRegex(ValueError, "needs creator"):
            validate_entries([{**entry, "status": "verified"}])
        verified = {**entry, "status": "verified", "creator": "example", "topic": "review",
                    "language": "en", "verification_source": entry["url"],
                    "discusses_gravitas": True, "publication_date": "2026-01-01",
                    "verification_date": "2026-11-29", "thumbnail_rights": "unknown"}
        self.assertEqual(validate_entries([verified]), {entry["url"]})


if __name__ == "__main__":
    unittest.main()
