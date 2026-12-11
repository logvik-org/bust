"""Precompile bust's Jinja templates into the wheel.

Compiling the templates is most of the time of a first generation in a fresh
process. The wheel ships them compiled as bust/_compiled_templates, which bust
uses when the installed Jinja is the version they were compiled with. A source
checkout has no compiled templates and compiles the .j2 files when it needs them.
"""

import os
import runpy

import jinja2
from setuptools import setup
from setuptools.command.build_py import build_py

_ROOT = os.path.dirname(os.path.abspath(__file__))
_OPTIONS = runpy.run_path(os.path.join(_ROOT, "bust", "jinja_utils", "options.py"))


class _AnyFilter(dict):
    """Lets the templates compile without bust's filters, which are looked up
    by name only when a template renders."""

    def __contains__(self, name):
        return True

    def get(self, name, default=None):
        return super().get(name, _unknown_filter)


def _unknown_filter(value, *args, **kwargs):
    raise AssertionError("bust's filters are set at run time, not at build time")


class BuildPyWithCompiledTemplates(build_py):
    def run(self):
        super().run()
        if self.editable_mode:
            return
        target = os.path.join(self.build_lib, "bust", "_compiled_templates")
        env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(os.path.join(_ROOT, "bust", "templates")),
            trim_blocks=_OPTIONS["TRIM_BLOCKS"],
            lstrip_blocks=_OPTIONS["LSTRIP_BLOCKS"],
        )
        env.filters = _AnyFilter(env.filters)
        env.compile_templates(target, zip=None, ignore_errors=False)
        with open(os.path.join(target, "__init__.py"), "w", encoding="utf-8") as init:
            init.write(f'JINJA_VERSION = "{jinja2.__version__}"\n')


setup(cmdclass={"build_py": BuildPyWithCompiledTemplates})
