import sys

if sys.version_info < (3, 10):
    sys.stderr.write("sf-status: Python 3.10 oder neuer n\u00f6tig, gefunden %d.%d. "
                     "Bitte python3 aus Homebrew verwenden (SF_WATCHER_PYTHON).\n"
                     % sys.version_info[:2])
    sys.exit(1)

if sys.argv[1:] == ["statusline"]:  # runs every few seconds in every strand: skip the heavy cli import
    from .statusline import main as _statusline_main  # noqa: E402
    sys.exit(_statusline_main())

from .cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
