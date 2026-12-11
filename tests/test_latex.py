"""Descriptions in the LaTeX and HTML documentation."""

import pytest


def test_description_code_and_unknown_characters():
    pytest.importorskip("pylatexenc")
    from bust.jinja_utils.filters import utf8tolatex

    assert utf8tolatex("⚠️ Write `ctrl_reg` & 50% é") == (
        r" Write \texttt{ctrl{\_}reg} {\&} 50{\%} {\'e}"
    )


def test_html_description_escapes_and_keeps_code():
    from bust.jinja_utils.filters import utf8tohtml

    assert utf8tohtml("⚠️ Write `a<b` & <i>") == (
        "⚠️ Write <code>a&lt;b</code> &amp; &lt;i&gt;"
    )


def test_enum_names_are_escaped_in_the_field_list():
    pytest.importorskip("pylatexenc")
    from bust.generation import generate_files

    field = {
        "name": "lane_state",
        "type": "vector",
        "width": 2,
        "description": "State of the lane",
        "enums": [
            {"name": "in_step", "value": 0},
            {"name": "out_of_step", "value": 1},
        ],
    }
    register = {
        "name": "status",
        "sw": "ro",
        "hw": "w",
        "type": "fields",
        "address": "0x0",
        "fields": [field],
    }
    register_map = {
        "bus": {"type": "ipbus", "addr_width": 32, "data_width": 32},
        "module": {"name": "enum_demo", "description": "Enums", "register": [register]},
    }
    tex = generate_files(register_map)["enum_demo/doc/enum_demo.tex"]
    assert r"values: in{\_}step=0, out{\_}of{\_}step=1)" in tex
