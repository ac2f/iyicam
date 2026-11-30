"""Entry point of the packaged program: ``iyiCAM`` opens the window (and the files given to it), ``iyicam-cli``
runs the command line commands (``iyicam-cli --help``)."""
import os
import sys


def main() -> int:
    if sys.argv[1:2] == ["-m"] and len(sys.argv) > 2:
        # ``python -m module``: what a library run beside the program starts (CuPy's CUDA library finder runs
        # ``sys.executable -m cuda.pathfinder...``, and here that is this program)
        import runpy
        from iyicam.core import paths
        paths.use_gpu_libs()
        sys.argv = sys.argv[2:]
        runpy.run_module(sys.argv[0], run_name="__main__", alter_sys=True)
        return 0
    if os.path.basename(sys.argv[0]).lower().startswith("iyicam-cli"):
        from iyicam.cli import main as cli_main
        return cli_main(sys.argv[1:] or ["--help"])
    from iyicam.__main__ import main as run
    return run()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()      # (the nesting starts helper processes: in the packaged program they are this program)
    sys.exit(main())
