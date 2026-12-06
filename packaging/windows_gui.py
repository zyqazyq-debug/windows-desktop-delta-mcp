"""Windowed entry point for the single-file Windows distribution."""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from desktop_core.gui import main
    main()
