"""Output file generation module for bust.

This module handles the creation of all output files: the local-bus VHDL stack
(regfile package, regfile, bus endpoint), the starter top level the user owns,
the UVVM testbench, language headers, and documentation. It manages the directory structure and
coordinates file generation from the Module, Bus, Header, and Documentation
instances.
"""

import enum
import os
import logging
import shutil
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Union

from bust.core.bus import Bus
from bust.core.module import Module
from bust.exceptions import EditedOutputError, FormatError
from bust.generators.documentation_generator import DocumentationGenerator
from bust.generators.factory import GeneratorFactory
from bust.generators.header_generator import HeaderGenerator
from bust.interaction import ConsoleInteractionHandler
from bust.jinja_utils import environment
from bust.settings import Settings
from bust.stamp import (
    apply_stamp,
    current_time,
    is_edited,
    read_stamp,
    read_stamp_from_file,
    register_map_hash,
    unstamped_hash,
)
from bust.utils.file_utils import write_string_to_file
from bust.utils.json_utils import parse_json_text
from bust.validation.schema_check import check_register_map

logger = logging.getLogger(__name__)

# Per-bus endpoint and testbench generators. Adding a bus is a new entry plus
# its templates; the file name comes from the bus's endpoint_suffix.
_ENDPOINT_GENERATORS = {
    "axi": GeneratorFactory.generate_axi_endpoint_vhdl,
    "ipbus": GeneratorFactory.generate_ipb_endpoint_vhdl,
    "sbi": GeneratorFactory.generate_sbi_endpoint_vhdl,
    "avalon": GeneratorFactory.generate_avalon_endpoint_vhdl,
    "wishbone": GeneratorFactory.generate_wishbone_endpoint_vhdl,
    "apb": GeneratorFactory.generate_apb_endpoint_vhdl,
}
_TESTBENCH_GENERATORS = {
    "axi": GeneratorFactory.generate_localbus_axi_testbench_vhdl,
    "ipbus": GeneratorFactory.generate_localbus_ipbus_testbench_vhdl,
    "sbi": GeneratorFactory.generate_localbus_sbi_testbench_vhdl,
    "avalon": GeneratorFactory.generate_localbus_avalon_testbench_vhdl,
    "wishbone": GeneratorFactory.generate_localbus_wishbone_testbench_vhdl,
    "apb": GeneratorFactory.generate_localbus_apb_testbench_vhdl,
}


def top_level_path(module: Module, settings: Optional[Settings] = None) -> str:
    """The key of the starter <module>.vhd in the outputs of `module`."""
    settings = settings or Settings(None)
    return _top_level_path(module.name, settings)


def _top_level_path(name: str, settings: Settings) -> str:
    return f"{name}/{settings.hdl_dir}/{name}.vhd"


def _output_renderers(
    name: str,
    bus_type: str,
    settings: Settings,
    localbus: bool,
    headers: bool,
    documentation: bool,
) -> Dict[str, Callable[[Module], str]]:
    """The renderer of each output file by its path, in the order the CLI
    writes them. The paths need only the module name and bus type, so bust can
    find the files of a register map without building its module."""
    hdl = f"{name}/{settings.hdl_dir}"
    endpoint_suffix = Bus.BUS_CONFIG[bus_type]["endpoint_suffix"]
    vhdl = GeneratorFactory
    renderers: Dict[str, Callable[[Module], str]] = {}
    if localbus:
        renderers[f"{hdl}/{name}_localbus_pkg.vhd"] = (
            vhdl.generate_localbus_package_vhdl
        )
        renderers[f"{hdl}/{name}_regfile_pkg.vhd"] = vhdl.generate_regfile_package_vhdl
        renderers[f"{hdl}/{name}_regfile.vhd"] = vhdl.generate_regfile_vhdl
        renderers[f"{hdl}/{name}_{endpoint_suffix}.vhd"] = _ENDPOINT_GENERATORS[
            bus_type
        ]
        renderers[_top_level_path(name, settings)] = vhdl.generate_module_top_vhdl
        tb = f"{name}/{settings.tb_dir}/{name}_tb.vhd"
        renderers[tb] = _TESTBENCH_GENERATORS[bus_type]
    if headers:
        header = HeaderGenerator
        base = f"{name}/{settings.header_dir}/{name}"
        renderers[f"{base}.h"] = lambda m: header(m).generate_c_header()
        renderers[f"{base}.hpp"] = lambda m: header(m).generate_cpp_header()
        renderers[f"{base}.py"] = lambda m: header(m).generate_python_header()
        if bus_type == "ipbus":
            renderers[f"{base}.xml"] = lambda m: header(m).generate_ipbus_addr_table()
    if documentation:
        doc = DocumentationGenerator
        base = f"{name}/{settings.doc_dir}/{name}"
        renderers[f"{base}.tex"] = lambda m: doc(m).generate_tex_documentation()
        renderers[f"{base}.html"] = lambda m: doc(m).generate_html_documentation()
        renderers[f"{base}.md"] = lambda m: doc(m).generate_markdown_documentation()
    return renderers


def _render_unstamped(
    module: Module,
    settings: Settings,
    localbus: bool,
    headers: bool,
    documentation: bool,
) -> Dict[str, str]:
    renderers = _output_renderers(
        module.name, module.bus.bus_type, settings, localbus, headers, documentation
    )
    return {path: render(module) for path, render in renderers.items()}


def module_outputs(
    module: Module,
    settings: Optional[Settings] = None,
    localbus: bool = True,
    headers: bool = True,
    documentation: bool = True,
    *,
    map_hash: str,
) -> Dict[str, str]:
    """Render the output files of `module` without writing them.

    Args:
        module: Module instance with register definitions.
        settings: Names the hdl, tb, header and doc directories.
        localbus: Include the local-bus VHDL stack, the starter top level and
            the testbench.
        headers: Include the language headers.
        documentation: Include the LaTeX, HTML and Markdown documentation.
        map_hash: The `register_map_hash` of the register map of `module`,
            for the stamp of each file.

    Returns:
        The content of each file by its path relative to the output directory,
        such as ``uart/hdl/uart_regfile.vhd``, in the order the CLI writes them.
        The paths use ``/`` on every platform.
    """
    settings = settings or Settings(None)
    time = current_time()
    unstamped = _render_unstamped(module, settings, localbus, headers, documentation)
    return {path: apply_stamp(text, map_hash, time) for path, text in unstamped.items()}


def _module_from_register_map(data: Any, text: Optional[str] = None) -> Module:
    report = check_register_map(data, text)
    if report.errors:
        raise FormatError("\n".join(str(problem) for problem in report.errors))
    return Module(data["module"], Bus(data["bus"]), Settings(None))


def generate_files(register_map: Union[str, Dict[str, Any]]) -> Dict[str, str]:
    """Render every output file of a register map, without touching the disk.

    The paths and contents are the ones `bust FILE -o DIR -p` writes under DIR.
    The starter top level, at `top_level_path`, is always included. The CLI
    writes it only when the file is missing, and a caller that keeps files
    should do the same, since the user edits that file.

    Args:
        register_map: The JSON or JSON5 text of a register map, or the register
            map as `json.loads` returns it.

    Returns:
        The content of each file by its path, see `module_outputs`.

    Raises:
        FormatError: If the register map does not parse or breaks the schema.
            The message lists every problem.
        RuntimeError: If bust rejects the register map, such as two registers
            at one address.
    """
    if isinstance(register_map, str):
        data = parse_json_text(register_map, "<register map>")
        module = _module_from_register_map(data, register_map)
    else:
        data = register_map
        module = _module_from_register_map(data)
    return module_outputs(module, map_hash=register_map_hash(data))


def write_files(
    register_map_file: str,
    output_dir: Optional[str] = None,
    headers: bool = True,
    documentation: bool = True,
    force: bool = False,
) -> List[str]:
    """Write the output files of a register map, as `bust FILE -o DIR -p`
    does, and return the paths of the files it wrote.

    It writes a file only when its content changed, so an unchanged register
    map writes nothing and returns in well under a millisecond: call it before
    every build or simulation. The starter top level is written only when it is
    missing. No PDF is built.

    Args:
        register_map_file: The JSON or JSON5 register map.
        output_dir: Where to write, by default the directory of the register map.
        headers: Write the language headers.
        documentation: Write the LaTeX, HTML and Markdown documentation.
        force: Overwrite generated files even if they were edited by hand.

    Raises:
        FormatError: As `generate_files`.
        RuntimeError: As `generate_files`.
        EditedOutputError: If generated files were edited by hand or carry no
            bust stamp, and `force` is not set. bust writes every other file
            first.
    """
    with open(register_map_file, encoding="utf-8") as file:
        text = file.read()
    data = parse_json_text(text, register_map_file)
    map_hash = register_map_hash(data)
    settings = Settings(register_map_file)
    gen_settings: Dict[str, Union[bool, str]] = {
        "dir": output_dir or settings.project_path,
        "force_ow": force,
        "gen_localbus": True,
        "gen_header": headers,
        "gen_doc": documentation,
    }
    if not force and _is_up_to_date(data, map_hash, settings, gen_settings):
        return []
    module = _module_from_register_map(data, text)
    outcomes = _write_outputs(settings, module, gen_settings, map_hash)
    if outcomes[_WriteOutcome.REFUSED]:
        raise EditedOutputError(outcomes[_WriteOutcome.REFUSED])
    return outcomes[_WriteOutcome.WRITTEN]


def _is_up_to_date(
    data: Any,
    map_hash: str,
    settings: Settings,
    gen_settings: Dict[str, Union[bool, str]],
) -> bool:
    """Whether every output file exists and was generated from this register
    map by this bust version, reading only the stamps. A map that would not
    pass the checks is never up to date, so the full run reports it."""
    try:
        renderers = _output_renderers(
            data["module"]["name"],
            data["bus"]["type"],
            settings,
            bool(gen_settings["gen_localbus"]),
            bool(gen_settings["gen_header"]),
            bool(gen_settings["gen_doc"]),
        )
    except (KeyError, TypeError):
        return False
    proj_dir = os.path.expanduser(str(gen_settings["dir"]))
    top = _top_level_path(data["module"]["name"], settings)
    for relative_path in renderers:
        path = os.path.join(proj_dir, relative_path)
        if relative_path == top:
            if not os.path.isfile(path):
                return False
            continue
        try:
            stamp = read_stamp_from_file(path)
        except (OSError, UnicodeDecodeError):
            return False
        if (
            stamp is None
            or stamp.map_hash != map_hash
            or stamp.version != environment.__VERSION__
        ):
            return False
    return True


def _write_top(path, starter, gen_settings) -> bool:
    """Write the starter <module>.vhd if it is missing, or replace it if asked,
    and say whether it was written.

    <module>.vhd is the user's file. bust writes a starter once and does not
    change the file again, not even with -f. With replace_top it writes a fresh
    starter and keeps the old file as <module>.vhd.bak.
    """
    mod_hdl, filename = os.path.split(path)
    if not os.path.isfile(path):
        write_string_to_file(starter, filename, mod_hdl, True)
        logger.info(
            f"Wrote {path}, a starting point that is yours to edit. "
            "bust will not change it again."
        )
        return True
    if gen_settings.get("replace_top"):
        backup = path + ".bak"
        if not gen_settings["force_ow"]:
            if not sys.stdin.isatty():
                raise FileExistsError(
                    f"There is no terminal to ask whether to replace {path}. "
                    "Run bust with --replace-top -f to replace it."
                )
            answer = ConsoleInteractionHandler()(
                f"Replace {path} with a fresh starter and keep the old file as "
                f"{backup}? (y/N):"
            )
            if answer.upper() != "Y":
                logger.warning(f"Did not replace {path}")
                return False
        shutil.copyfile(path, backup)
        write_string_to_file(starter, filename, mod_hdl, True)
        logger.info(f"Replaced {path} with a fresh starter. The old file is {backup}.")
        return True
    if gen_settings["force_ow"]:
        logger.info(
            f"{path} is yours, so -f did not replace it. To replace it with a "
            "fresh starter, run bust with --replace-top."
        )
    return False


class _WriteOutcome(enum.Enum):
    WRITTEN = "written"
    UNCHANGED = "unchanged"
    REFUSED = "refused"


def _write_generated(
    path: str, unstamped: str, map_hash: str, force: bool
) -> _WriteOutcome:
    """Write a generated file if its content changed, keeping the stamp time
    when only the register map hash changed. A file that was edited by hand,
    or has no stamp, is written only with `force`."""
    time = current_time()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as file:
            existing = file.read()
        stamp = read_stamp(existing)
        if stamp is None or is_edited(existing, stamp):
            if not force:
                reason = "has no bust stamp" if stamp is None else "was edited"
                logger.warning(f"{path} {reason}, so bust did not overwrite it.")
                return _WriteOutcome.REFUSED
        elif stamp.file_hash == unstamped_hash(unstamped):
            if stamp.map_hash == map_hash:
                return _WriteOutcome.UNCHANGED
            time = stamp.time
    directory, filename = os.path.split(path)
    write_string_to_file(
        apply_stamp(unstamped, map_hash, time), filename, directory, True
    )
    return _WriteOutcome.WRITTEN


def _write_outputs(
    settings: Settings,
    module: Module,
    gen_settings: Dict[str, Union[bool, str]],
    map_hash: str,
) -> Dict[_WriteOutcome, List[str]]:
    """Write the output files of `module` and sort their paths by outcome."""
    proj_dir = os.path.expanduser(str(gen_settings["dir"]))
    unstamped = _render_unstamped(
        module,
        settings,
        localbus=bool(gen_settings.get("gen_localbus")),
        headers=bool(gen_settings["gen_header"]),
        documentation=bool(gen_settings["gen_doc"]),
    )
    top = top_level_path(module, settings)
    outcomes: Dict[_WriteOutcome, List[str]] = {
        outcome: [] for outcome in _WriteOutcome
    }
    for relative_path, text in unstamped.items():
        path = os.path.join(proj_dir, *relative_path.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if relative_path == top:
            starter = apply_stamp(text, map_hash, current_time())
            is_written = _write_top(path, starter, gen_settings)
            outcomes[
                _WriteOutcome.WRITTEN if is_written else _WriteOutcome.UNCHANGED
            ].append(path)
        else:
            force = bool(gen_settings["force_ow"])
            outcomes[_write_generated(path, text, map_hash, force)].append(path)
    return outcomes


def generate_output(settings, module, gen_settings, map_hash):
    """Write the output files of a module, and build the PDF if asked.

    Only files whose content changed are written, see `write_files`.

    Args:
        settings: Settings instance with paths and configuration.
        module: Module instance with register definitions.
        gen_settings: Dictionary with generation options:
            - dir: Output directory path
            - force_ow: Overwrite generated files even if they were edited
            - replace_top: Replace the user's <module>.vhd with a fresh starter
            - gen_localbus: Generate the local-bus VHDL stack and testbench
            - gen_header: Generate language headers
            - gen_doc: Generate documentation
            - gen_pdf: Generate PDF from LaTeX, if pdflatex is installed
        map_hash: The `register_map_hash` of the register map.

    Raises:
        EditedOutputError: As `write_files`.
    """
    proj_dir = os.path.expanduser(gen_settings["dir"])
    logger.info(f"Project path: {os.path.abspath(proj_dir)}")
    outcomes = _write_outputs(settings, module, gen_settings, map_hash)
    written = outcomes[_WriteOutcome.WRITTEN]
    total = sum(len(paths) for paths in outcomes.values())
    logger.info(f"Wrote {len(written)} of {total} files.")

    if gen_settings["gen_pdf"]:
        mod_doc = os.path.join(proj_dir, module.name, settings.doc_dir)
        tex = os.path.join(mod_doc, module.name + ".tex")
        pdf = os.path.join(mod_doc, module.name + ".pdf")
        if tex in written or not os.path.isfile(pdf):
            _build_pdf(module, mod_doc)

    if outcomes[_WriteOutcome.REFUSED]:
        raise EditedOutputError(outcomes[_WriteOutcome.REFUSED])


def _build_pdf(module, mod_doc):
    """Run pdflatex on <module>.tex, or say that the PDF was skipped when
    pdflatex is not installed. Neither stops the run."""
    pdflatex = shutil.which("pdflatex")
    if pdflatex is None:
        logger.info(
            "pdflatex is not on PATH, so bust skipped the PDF. "
            f"The documentation is in {os.path.join(mod_doc, module.name + '.html')}."
        )
        return
    logger.info("Generating Documentation PDF...")
    try:
        status = subprocess.call(
            [
                pdflatex,
                "--interaction=batchmode",
                f"--output-directory={mod_doc}",
                os.path.join(mod_doc, module.name + ".tex"),
            ],
            stdout=subprocess.DEVNULL,
        )
    except OSError as e:
        logger.error(f"Could not run pdflatex ({e}). Use -p to skip the PDF.")
    else:
        if status != 0:
            log = os.path.join(mod_doc, module.name + ".log")
            logger.warning(f"pdflatex reported errors. See {log}")
