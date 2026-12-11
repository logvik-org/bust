"""bust uses the templates precompiled into the wheel only when they were
compiled with the installed Jinja."""

import sys
import types

import jinja2
from jinja2 import FileSystemLoader, ModuleLoader

from bust.jinja_utils.environment import _template_loader


def _install_compiled_templates(monkeypatch, tmp_path, jinja_version):
    package = types.ModuleType("bust._compiled_templates")
    package.__file__ = str(tmp_path / "__init__.py")
    package.JINJA_VERSION = jinja_version
    monkeypatch.setitem(sys.modules, "bust._compiled_templates", package)


def test_source_checkout_compiles_the_j2_files():
    assert isinstance(_template_loader(), FileSystemLoader)


def test_precompiled_templates_are_used_with_the_same_jinja(monkeypatch, tmp_path):
    _install_compiled_templates(monkeypatch, tmp_path, jinja2.__version__)

    assert isinstance(_template_loader(), ModuleLoader)


def test_precompiled_templates_are_ignored_with_another_jinja(monkeypatch, tmp_path):
    _install_compiled_templates(monkeypatch, tmp_path, "0.0.0")

    assert isinstance(_template_loader(), FileSystemLoader)
