#!/bin/bash
# PDF身份证号码擦除工具 - 命令行启动脚本

cd "$(dirname "$0")"

# 激活虚拟环境
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

# 显示帮助或处理参数
if [ $# -eq 0 ]; then
    python -m pdf_id_eraser.main --help
else
    python -m pdf_id_eraser.main "$@"
fi
