"""Windowed entry point for the single-file Windows distribution."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    # Dispatch before the GUI, map registry, MCP runtime, or any input backend is imported.
    if "--preview" in sys.argv[1:]:
        if sys.stdout is None:
            raise SystemExit(2)
        from examples.preview_recipe import main as preview
        args = sys.argv[2:] if sys.argv[1] == "--preview" else ["--invalid"]
        raise SystemExit(preview(args))
    from desktop_core.gui import main
    main()
