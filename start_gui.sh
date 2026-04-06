#!/bin/bash
# PDF身份证号码擦除工具 - 启动脚本

cd "$(dirname "$0")"

# 激活虚拟环境
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

# 启动GUI
python -m pdf_id_eraser.gui.main_window
