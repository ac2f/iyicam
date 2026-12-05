"""What a Windows service runs from a source checkout (not the packaged program): the real Python, not the small
``python.exe`` of a venv (that one starts the real Python as another process, and the Service Control Manager would talk
to the wrong one).  The folders of the venv and of the checkout come as ``--path`` arguments; what follows ``--`` is
the iyiCAM command line (``service-run agent --home ...``).  See :mod:`iyicam.share.services`."""
import sys


def main() -> int:
    args = sys.argv[1:]
    extra = []
    while args and args[0] == "--path" and len(args) > 1:
        extra.append(args[1])
        args = args[2:]
    if args and args[0] == "--":
        args = args[1:]
    sys.path[:0] = extra
    import site
    for p in extra:                                  # (.pth files of the venv: an editable install of iyiCAM)
        site.addsitedir(p)
    from iyicam.cli import main as cli_main
    return cli_main(args)


if __name__ == "__main__":
    sys.exit(main())
