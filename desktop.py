"""PyInstaller entry point: no account data or workspace content is bundled."""
import sys

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--smoke-test":
        from gettoken.desktop_smoke import main
        raise SystemExit(main(sys.argv[2]))
    from gettoken.desktop import main
    main()
