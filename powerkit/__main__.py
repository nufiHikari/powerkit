"""允许通过 python -m powerkit 调用同一个命令行入口。"""

from powerkit.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
