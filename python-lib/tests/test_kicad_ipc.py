"""Tests for KiCad IPC instance detection module."""

import os
import platform
import tempfile
from pathlib import Path
from unittest import mock

import sys

import pytest

from kiassist_utils.kicad_ipc import (
    get_ipc_socket_dir,
    discover_socket_files,
    socket_path_to_uri,
    get_open_project_paths,
    is_project_open,
)


class TestGetIpcSocketDir:
    """Tests for get_ipc_socket_dir function."""

    def test_linux_socket_dir(self):
        """Test socket directory on Linux."""
        with mock.patch('kiassist_utils.kicad_ipc._CURRENT_PLATFORM', 'Linux'):
            with mock.patch.dict(os.environ, {'HOME': '/home/testuser'}, clear=False):
                # When flatpak path doesn't exist, return default
                result = get_ipc_socket_dir()
                assert result == Path("/tmp/kicad")

    def test_windows_socket_dir(self):
        """Test socket directory on Windows."""
        with mock.patch('kiassist_utils.kicad_ipc._CURRENT_PLATFORM', 'Windows'):
            with mock.patch('kiassist_utils.kicad_ipc.gettempdir', return_value=r'C:\Users\test\AppData\Local\Temp'):
                result = get_ipc_socket_dir()
                # Check the path parts are correct (platform-independent)
                assert str(result).replace('/', '\\').endswith('kicad')
                assert 'AppData' in str(result) or 'Temp' in str(result)

    def test_macos_socket_dir(self):
        """Test socket directory on macOS."""
        with mock.patch('kiassist_utils.kicad_ipc._CURRENT_PLATFORM', 'Darwin'):
            with mock.patch.dict(os.environ, {'HOME': '/Users/testuser'}, clear=False):
                # When flatpak path doesn't exist, return default
                result = get_ipc_socket_dir()
                assert result == Path("/tmp/kicad")


class TestDiscoverSocketFiles:
    """Tests for discover_socket_files function."""

    def test_linux_returns_empty_when_dir_not_exists(self):
        """Test that Linux returns empty list when socket dir doesn't exist."""
        with mock.patch('kiassist_utils.kicad_ipc._CURRENT_PLATFORM', 'Linux'):
            with mock.patch.dict(os.environ, {'HOME': '/nonexistent'}, clear=False):
                result = discover_socket_files()
                assert result == []

    def test_linux_discovers_socket_files(self):
        """Test that Linux discovers actual socket files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            socket_dir = Path(tmpdir) / "kicad"
            socket_dir.mkdir()
            
            # Create some socket files
            (socket_dir / "api.sock").touch()
            (socket_dir / "api-1.sock").touch()
            (socket_dir / "other.txt").touch()  # Should be ignored
            
            with mock.patch('kiassist_utils.kicad_ipc._CURRENT_PLATFORM', 'Linux'):
                with mock.patch('kiassist_utils.kicad_ipc.get_ipc_socket_dir', return_value=socket_dir):
                    result = discover_socket_files()
                    
                    # Should find the two socket files, sorted
                    assert len(result) == 2
                    assert result[0] == socket_dir / "api-1.sock"
                    assert result[1] == socket_dir / "api.sock"


class TestSocketPathToUri:
    """Tests for socket_path_to_uri function."""

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX path semantics")
    def test_linux_uri_format(self):
        """Test URI format on Linux."""
        socket_file = Path("/tmp/kicad/api.sock")
        result = socket_path_to_uri(socket_file)
        assert result == "ipc:///tmp/kicad/api.sock"

    def test_windows_uri_format(self):
        """Test URI format on Windows."""
        socket_file = Path("C:\\Users\\test\\AppData\\Local\\Temp\\kicad\\api.sock")
        result = socket_path_to_uri(socket_file)
        # On Windows, Path will use backslashes
        assert result.startswith("ipc://")
        assert "kicad" in result
        assert "api.sock" in result


class TestGetOpenProjectPaths:
    """Tests for get_open_project_paths function."""

    def test_returns_empty_when_no_instances(self):
        """Test that empty list is returned when no instances are detected."""
        with mock.patch('kiassist_utils.kicad_ipc.detect_kicad_instances', return_value=[]):
            result = get_open_project_paths()
            assert result == []

    def test_returns_project_paths(self):
        """Test that project paths are extracted from instances."""
        mock_instances = [
            {'project_path': '/path/to/project1', 'socket_path': 'socket1'},
            {'project_path': '/path/to/project2', 'socket_path': 'socket2'},
            {'project_path': '', 'socket_path': 'socket3'},  # Empty path should be excluded
        ]
        with mock.patch('kiassist_utils.kicad_ipc.detect_kicad_instances', return_value=mock_instances):
            result = get_open_project_paths()
            assert len(result) == 2
            assert '/path/to/project1' in result
            assert '/path/to/project2' in result


class TestIsProjectOpen:
    """Tests for is_project_open function."""

    def test_returns_true_when_project_is_open(self):
        """Test that True is returned when project is in open list."""
        with mock.patch('kiassist_utils.kicad_ipc.get_open_project_paths', return_value=['/path/to/project']):
            result = is_project_open('/path/to/project')
            assert result is True

    def test_returns_false_when_project_is_not_open(self):
        """Test that False is returned when project is not in open list."""
        with mock.patch('kiassist_utils.kicad_ipc.get_open_project_paths', return_value=['/path/to/other']):
            result = is_project_open('/path/to/project')
            assert result is False

    def test_handles_path_normalization(self):
        """Test that paths are normalized for comparison."""
        with mock.patch('kiassist_utils.kicad_ipc.get_open_project_paths', return_value=['/path/to/project']):
            # Test with trailing slash
            result = is_project_open('/path/to/project/')
            # Should still match after normalization
            assert result is True


# ===========================================================================
# ipc_save_document / ipc_revert_document
# ===========================================================================


class TestIpcSaveDocument:
    """Tests for the IPC-based SaveDocument helper."""

    def test_returns_error_when_kipy_not_available(self, tmp_path: Path):
        """When kipy is not installed, ipc_save_document returns success=False."""
        from kiassist_utils.kicad_ipc import ipc_save_document

        f = tmp_path / "test.kicad_sch"
        f.write_text("(kicad_sch)")

        with mock.patch.dict("sys.modules", {"kipy": None, "kipy.proto": None,
                                              "kipy.proto.common": None,
                                              "kipy.proto.common.types": None,
                                              "kipy.proto.common.types.base_types_pb2": None}):
            result = ipc_save_document(str(f))

        assert result["success"] is False
        assert "kicad-python" in result["error"]

    def test_returns_error_when_no_sockets(self, tmp_path: Path):
        """When no KiCad sockets are found, returns success=False."""
        from kiassist_utils.kicad_ipc import ipc_save_document

        f = tmp_path / "test.kicad_sch"
        f.write_text("(kicad_sch)")

        FakeKipy = mock.MagicMock()
        FakeKipy.proto.common.types.base_types_pb2.DocumentType.DOCTYPE_PCB = 1
        FakeKipy.proto.common.types.base_types_pb2.DocumentType.DOCTYPE_SCHEMATIC = 2

        with mock.patch.dict("sys.modules", {"kipy": FakeKipy,
                                              "kipy.proto": FakeKipy.proto,
                                              "kipy.proto.common": FakeKipy.proto.common,
                                              "kipy.proto.common.types": FakeKipy.proto.common.types,
                                              "kipy.proto.common.types.base_types_pb2": FakeKipy.proto.common.types.base_types_pb2}):
            with mock.patch("kiassist_utils.kicad_ipc.discover_socket_files", return_value=[]):
                result = ipc_save_document(str(f))

        assert result["success"] is False
        assert "No KiCad IPC sockets found" in result["error"]

    def test_saves_matching_document(self, tmp_path: Path):
        """When the matching document is found, save_document is called."""
        from kiassist_utils.kicad_ipc import ipc_save_document

        f = tmp_path / "test.kicad_sch"
        f.write_text("(kicad_sch)")

        # Build a fake document that will match by path
        fake_doc = mock.MagicMock()
        fake_doc.path = str(f)

        fake_kicad = mock.MagicMock()
        fake_kicad.get_open_documents.return_value = [fake_doc]

        FakeKipy = mock.MagicMock()
        FakeKipy.KiCad.return_value = fake_kicad
        FakeProto = mock.MagicMock()
        FakeProto.DocumentType.DOCTYPE_PCB = 1
        FakeProto.DocumentType.DOCTYPE_SCHEMATIC = 2

        with mock.patch.dict("sys.modules", {
            "kipy": FakeKipy,
            "kipy.proto": mock.MagicMock(),
            "kipy.proto.common": mock.MagicMock(),
            "kipy.proto.common.types": mock.MagicMock(),
            "kipy.proto.common.types.base_types_pb2": FakeProto,
        }):
            with mock.patch("kiassist_utils.kicad_ipc.discover_socket_files",
                            return_value=[Path("/tmp/kicad/api.sock")]):
                result = ipc_save_document(str(f))

        assert result["success"] is True
        assert result["method"] == "ipc"
        fake_kicad.save_document.assert_called_once_with(fake_doc)


class TestIpcRevertDocument:
    """Tests for the IPC-based RevertDocument helper."""

    def test_returns_error_when_kipy_not_available(self, tmp_path: Path):
        """When kipy is not installed, ipc_revert_document returns success=False."""
        from kiassist_utils.kicad_ipc import ipc_revert_document

        f = tmp_path / "test.kicad_sch"
        f.write_text("(kicad_sch)")

        with mock.patch.dict("sys.modules", {"kipy": None, "kipy.proto": None,
                                              "kipy.proto.common": None,
                                              "kipy.proto.common.types": None,
                                              "kipy.proto.common.types.base_types_pb2": None}):
            result = ipc_revert_document(str(f))

        assert result["success"] is False
        assert "kicad-python" in result["error"]

    def test_reverts_and_refreshes_matching_document(self, tmp_path: Path):
        """When the matching document is found, revert_document and refresh_editor are called."""
        from kiassist_utils.kicad_ipc import ipc_revert_document

        f = tmp_path / "test.kicad_sch"
        f.write_text("(kicad_sch)")

        fake_doc = mock.MagicMock()
        fake_doc.path = str(f)

        fake_kicad = mock.MagicMock()
        fake_kicad.get_open_documents.return_value = [fake_doc]

        FakeKipy = mock.MagicMock()
        FakeKipy.KiCad.return_value = fake_kicad
        FakeProto = mock.MagicMock()
        FakeProto.DocumentType.DOCTYPE_PCB = 1
        FakeProto.DocumentType.DOCTYPE_SCHEMATIC = 2

        with mock.patch.dict("sys.modules", {
            "kipy": FakeKipy,
            "kipy.proto": mock.MagicMock(),
            "kipy.proto.common": mock.MagicMock(),
            "kipy.proto.common.types": mock.MagicMock(),
            "kipy.proto.common.types.base_types_pb2": FakeProto,
        }):
            with mock.patch("kiassist_utils.kicad_ipc.discover_socket_files",
                            return_value=[Path("/tmp/kicad/api.sock")]):
                result = ipc_revert_document(str(f))

        assert result["success"] is True
        assert result["method"] == "ipc"
        fake_kicad.revert_document.assert_called_once_with(fake_doc)
        fake_kicad.refresh_editor.assert_called_once_with(fake_doc)

