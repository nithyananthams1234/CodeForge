import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.main import delete_uploaded_repository


class RepositoryApiTests(unittest.TestCase):
    def test_repository_delete_handles_read_only_git_pack_files(self):
        repository_id = str(uuid4())
        with tempfile.TemporaryDirectory() as temporary_directory:
            uploads = Path(temporary_directory)
            repository = uploads / repository_id
            pack_directory = repository / ".git" / "objects" / "pack"
            pack_directory.mkdir(parents=True)
            pack_index = pack_directory / "pack-example.idx"
            pack_index.write_text("test", encoding="utf-8")
            pack_index.chmod(stat.S_IREAD)

            with (
                patch("app.main.UPLOAD_DIR", uploads),
                patch("app.main.clear_repository_approvals"),
                patch("app.main.delete_resource_owner"),
            ):
                result = delete_uploaded_repository(repository_id)

        self.assertTrue(result["success"])
        self.assertFalse(repository.exists())


if __name__ == "__main__":
    unittest.main()
