#!/usr/bin/env python3
"""Build a local, patched copy of the LCG view's Geant4 CMake config.

DD4hep built against Geant4 (true of the LCG releases on CVMFS) makes
find_package(DD4hep) transitively require Geant4's full visualization stack
(X11, OpenGL, Qt5, Motif, ...) via Geant4Config.cmake's find_dependency()
calls. Those all come from the gccenv pixi environment (Motif as
openmotif/openmotif-dev) or the LCG view, and are needed for real once the
Geant4 examples are built: DDG4 links libG4interfaces, which needs
libXm.so.4 at runtime. What doesn't work is the view's config files
themselves: several of them locate the real LCG install *relative to their
own file location* (true in the view, false once copied elsewhere). This
script copies the view's lib64/cmake/Geant4 directory out to a writable
location and points those at the real prefix directly instead.

Usage: patch_geant4_cmake.py <lcg_view_dir> <output_dir>
Then pass -DGeant4_DIR=<output_dir> to ACTS's cmake configure.
"""
import pathlib
import shutil
import sys


def replace_or_die(path: pathlib.Path, old: str, new: str) -> None:
    text = path.read_text()
    if old not in text:
        sys.exit(
            f"error: expected text not found in {path}\n"
            "The LCG Geant4 CMake config has likely changed shape; this "
            "script needs to be updated to match. Expected:\n" + old
        )
    path.write_text(text.replace(old, new))


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(f"usage: {sys.argv[0]} <lcg_view_dir> <output_dir>")
    lcg_view = pathlib.Path(sys.argv[1]).resolve()
    out_dir = pathlib.Path(sys.argv[2]).resolve()

    src = lcg_view / "lib64" / "cmake" / "Geant4"
    if not src.is_dir():
        sys.exit(f"error: {src} does not exist")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    # follow_symlinks: the view's cmake dir is a tree of symlinks into
    # /cvmfs/sft.cern.ch/lcg/releases/..., which get rewritten below to
    # point at the view itself, not the copy -- dereference them into real
    # files first so they're actually writable.
    shutil.copytree(src, out_dir, symlinks=False)

    replace_or_die(
        out_dir / "Geant4Config.cmake",
        'get_filename_component(Geant4_INCLUDE_DIR "${_geant4_thisdir}/../../../include/Geant4" ABSOLUTE)',
        f'set(Geant4_INCLUDE_DIR "{lcg_view}/include/Geant4")',
    )
    # DD4hep turns Geant4_CXX_FLAGS into compile options of everything using
    # Geant4 through it (Geant4::Interface, hence DD4hep::DDG4), and the flag
    # string ends in -std=c++17 -- which lands after CMake's own
    # -std=gnu++20 and breaks ACTS's C++20 code. The standard is the
    # consumer's choice (compile features already require >= 17); drop it.
    replace_or_die(
        out_dir / "Geant4Config.cmake",
        " -ftls-model=global-dynamic -std=c++17\")",
        " -ftls-model=global-dynamic\")",
    )

    # PTLConfig.cmake, PTLTargets.cmake and Geant4LibraryDepends.cmake each
    # compute their real prefix as a fixed number of parent directories
    # above their own file location -- correct inside the view, wrong once
    # copied out. Hardcode the real view path instead.
    replace_or_die(
        out_dir / "PTL" / "PTLConfig.cmake",
        'get_filename_component(PACKAGE_PREFIX_DIR "${CMAKE_CURRENT_LIST_DIR}/../../../../" ABSOLUTE)',
        f'set(PACKAGE_PREFIX_DIR "{lcg_view}")',
    )
    for rel, up_count in [
        ("PTL/PTLTargets.cmake", 4),
        ("Geant4LibraryDepends.cmake", 3),
    ]:
        gets = "\n".join(
            ['get_filename_component(_IMPORT_PREFIX "${CMAKE_CURRENT_LIST_FILE}" PATH)']
            + ['get_filename_component(_IMPORT_PREFIX "${_IMPORT_PREFIX}" PATH)'] * up_count
        )
        replace_or_die(
            out_dir / rel,
            f"# Compute the installation prefix relative to this file.\n{gets}",
            f'set(_IMPORT_PREFIX "{lcg_view}")',
        )

    print(f"Patched Geant4 CMake config written to {out_dir}")


if __name__ == "__main__":
    main()
