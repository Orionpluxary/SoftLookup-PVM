"""Standard-Python unit tests for SoftLookup-PVM client SDK and CPython patcher."""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import runtime_client  # noqa: E402


class FakeSoftLookupSys:
    """In-memory mock of SoftLookup-PVM C hooks on sys."""

    def __init__(self) -> None:
        self.enabled = False
        self.key_misses = 0
        self.attr_misses = 0

    def set_soft_lookup(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def get_soft_lookup(self) -> bool:
        return self.enabled

    def get_soft_lookup_stats(self) -> dict[str, int]:
        return {
            "soft_key_misses": self.key_misses,
            "soft_attr_misses": self.attr_misses,
        }

    def reset_soft_lookup_stats(self) -> None:
        self.key_misses = 0
        self.attr_misses = 0


def _create_mock_cpython(root: Path) -> None:
    for rel in ("Include/internal", "Python", "Objects"):
        (root / rel).mkdir(parents=True, exist_ok=True)

    (root / "Makefile.pre.in").write_text(
        "\t\tPython/mysnprintf.o \\\n",
        encoding="utf-8",
    )
    (root / "Python" / "getcompiler.c").write_text(
        '#define COMPILER "[GCC " __VERSION__ "]"\n'
        '#define COMPILER "[Clang " __clang_version__ "]"\n',
        encoding="utf-8",
    )
    (root / "Python" / "pylifecycle.c").write_text(
        '#include "pycore_audit.h"\nvoid init(void) {\n    _Py_InitVersion();\n}\n',
        encoding="utf-8",
    )
    (root / "Python" / "sysmodule.c").write_text(
        '#include "pycore_audit.h"\nstatic PyMethodDef sys_methods[] = {\n    {NULL, NULL}\n};\n',
        encoding="utf-8",
    )
    (root / "Objects" / "dictobject.c").write_text(
        '#include "pycore_bitutils.h"\n'
        "PyObject *f(void) {\n"
        "    if (ix == DKIX_EMPTY) {\n"
        "        _PyErr_SetKeyError(key);\n"
        "        return NULL;\n"
        "    }\n"
        "    return value;\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "Objects" / "abstract.c").write_text(
        '#include "pycore_abstract.h"\n'
        "PyObject *sub(PyObject *o, PyObject *key) {\n"
        "    PyMappingMethods *m = Py_TYPE(o)->tp_as_mapping;\n"
        "    if (m && m->mp_subscript) {\n"
        "        PyObject *item = m->mp_subscript(o, key);\n"
        '        assert(_Py_CheckSlotResult(o, "__getitem__", item != NULL));\n'
        "        return item;\n"
        "    }\n"
        "    return NULL;\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "Objects" / "object.c").write_text(
        '#include "pycore_brc.h"\n'
        "PyObject *PyObject_GetAttr(PyObject *v, PyObject *name) {\n"
        "    if (result == NULL) {\n"
        "        _PyObject_SetAttributeErrorContext(v, name);\n"
        "    }\n"
        "    return result;\n"
        "}\n"
        "_PyStackRef get_attr_sr(PyObject *v, PyObject *name) {\n"
        "    if (tp->tp_getattro == _Py_type_getattro) {\n"
        "        _PyStackRef result = _Py_type_getattro_stackref((PyTypeObject *)v, name, NULL);\n"
        "        if (PyStackRef_IsNull(result)) {\n"
        "            _PyObject_SetAttributeErrorContext(v, name);\n"
        "        }\n"
        "        return result;\n"
        "    }\n"
        "    if (result == NULL) {\n"
        "        _PyObject_SetAttributeErrorContext(v, name);\n"
        "        return PyStackRef_NULL;\n"
        "    }\n"
        "    return PyStackRef_FromPyObjectSteal(result);\n"
        "}\n"
        "int get_meth(_PyStackRef *self, _PyStackRef *method) {\n"
        "    if (descr != NULL) {\n"
        "        assert(!PyStackRef_IsNull(*method));\n"
        "        PyStackRef_CLEAR(*self);\n"
        "        return 0;\n"
        "    }\n"
        "\n"
        '    PyErr_Format(PyExc_AttributeError,\n'
        '                 "\'%.100s\' object has no attribute \'%U\'",\n'
        "                 tp->tp_name, name);\n"
        "}\n",
        encoding="utf-8",
    )


class TestSoftLookupClientAndPatcher(unittest.TestCase):
    def test_client_fallback_on_standard_python(self) -> None:
        if hasattr(sys, "set_soft_lookup"):
            self.skipTest("Running under SoftLookup-PVM runtime")
        self.assertFalse(runtime_client.is_soft_lookup_supported())
        self.assertFalse(runtime_client.is_enabled())
        self.assertEqual(
            runtime_client.get_stats(),
            {"soft_key_misses": 0, "soft_attr_misses": 0},
        )
        with self.assertRaises(RuntimeError):
            runtime_client.set_enabled(True)
        with self.assertRaises(RuntimeError):
            with runtime_client.soft_lookup():
                pass

    def test_client_context_manager_restores_state_on_exception(self) -> None:
        fake = FakeSoftLookupSys()
        fake.key_misses = 7
        with (
            mock.patch.object(sys, "set_soft_lookup", fake.set_soft_lookup, create=True),
            mock.patch.object(sys, "get_soft_lookup", fake.get_soft_lookup, create=True),
            mock.patch.object(sys, "get_soft_lookup_stats", fake.get_soft_lookup_stats, create=True),
            mock.patch.object(sys, "reset_soft_lookup_stats", fake.reset_soft_lookup_stats, create=True),
        ):
            self.assertTrue(runtime_client.is_soft_lookup_supported())
            with self.assertRaises(ValueError):
                with runtime_client.soft_lookup(auto_reset_stats=True):
                    self.assertTrue(runtime_client.is_enabled())
                    self.assertEqual(runtime_client.get_stats()["soft_key_misses"], 0)
                    raise ValueError("boom")
            self.assertFalse(runtime_client.is_enabled())

    def test_apply_patch_all_files_and_idempotent(self) -> None:
        patch_path = PROJECT_ROOT / "scripts" / "apply_patch.py"
        spec = importlib.util.spec_from_file_location("apply_patch", patch_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _create_mock_cpython(repo)
            with redirect_stdout(io.StringIO()):
                mod.apply_patches(str(repo))

            self.assertTrue((repo / "Include" / "internal" / "pycore_softlookup.h").is_file())
            self.assertTrue((repo / "Python" / "softlookup.c").is_file())
            self.assertIn("Python/softlookup.o", (repo / "Makefile.pre.in").read_text(encoding="utf-8"))
            self.assertIn("_Py_SoftLookup_RecordKeyMiss", (repo / "Objects" / "dictobject.c").read_text(encoding="utf-8"))
            self.assertIn("_Py_SoftLookup_RecordAttrMiss", (repo / "Objects" / "object.c").read_text(encoding="utf-8"))

            snapshot = (repo / "Objects" / "object.c").read_text(encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                mod.apply_patches(str(repo))
            self.assertEqual((repo / "Objects" / "object.c").read_text(encoding="utf-8"), snapshot)

    def test_apply_patch_raises_on_missing_anchor(self) -> None:
        patch_path = PROJECT_ROOT / "scripts" / "apply_patch.py"
        spec = importlib.util.spec_from_file_location("apply_patch", patch_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _create_mock_cpython(repo)
            (repo / "Makefile.pre.in").write_text("# empty\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                with redirect_stdout(io.StringIO()):
                    mod.apply_patches(str(repo))


if __name__ == "__main__":
    unittest.main()
