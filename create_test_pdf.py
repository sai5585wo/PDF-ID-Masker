#!/usr/bin/env python3
"""
创建测试PDF文件，包含身份证号码
"""

import os
import sys
from pathlib import Path

# 添加项目根目录到Python路径
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

try:
    import fitz  # PyMuPDF
    print("PyMuPDF可用，开始创建测试PDF...")
except ImportError:
    print("错误: PyMuPDF未安装。无法创建测试PDF。")
    print("请运行: pip install PyMuPDF")
    sys.exit(1)


def create_test_pdf(output_path: str = "test_id_card.pdf"):
    """创建测试PDF文件"""

    # 测试文本，包含身份证号码
    test_text = """
    用户信息表格

    用户1:
    姓名: 张三
    身份证号码: 110101199003071234
    出生日期: 1990年3月7日
    地址: 北京市东城区

    用户2:
    姓名: 李四
    身份证号码: 44030119851212123X
    出生日期: 1985年12月12日
    地址: 广东省深圳市罗湖区

    无效测试数据:
    假身份证1: 123456789012345678
    假身份证2: 110101199013071234 (无效月份13)
    假身份证3: 110101199002301234 (无效日期2月30日)

    其他信息:
    手机号码: 13800138000
    电子邮件: test@example.com
    """

    try:
        # 创建新的PDF文档
        doc = fitz.open()

        # 添加页面
        page = doc.new_page()

        # 设置文本位置和字体
        rect = fitz.Rect(50, 50, 550, 750)

        # 插入文本
        page.insert_textbox(rect, test_text,
                           fontsize=12,
                           fontname="helv",  # 使用Helvetica字体
                           align=0)  # 左对齐

        # 保存PDF
        doc.save(output_path)
        doc.close()

        print(f"测试PDF创建成功: {output_path}")
        print(f"文件大小: {os.path.getsize(output_path)} 字节")

        # 显示PDF中的部分内容
        print("\nPDF内容预览:")
        print("-" * 60)
        print(test_text[:500] + "..." if len(test_text) > 500 else test_text)
        print("-" * 60)

        return True

    except Exception as e:
        print(f"创建测试PDF时出错: {str(e)}")
        return False


def create_multipage_pdf(output_path: str = "test_multipage.pdf"):
    """创建多页测试PDF"""

    test_pages = [
        # 第1页
        """页面 1: 用户基本信息

        姓名: 王五
        身份证: 310101198010101234
        手机: 13900139000

        其他用户:
        姓名: 赵六
        身份证: 42010119750505123X
        """,

        # 第2页
        """页面 2: 合同信息

        本合同涉及以下人员:

        甲方代表:
        姓名: 孙七
        身份证: 330101199201011234

        乙方代表:
        姓名: 周八
        身份证: 50010119881212123X

        合同编号: CT20230001
        签订日期: 2023年1月15日
        """,

        # 第3页
        """页面 3: 财务信息

        银行账户信息:
        账户1:
        户名: 吴九
        身份证: 110101199003071235
        账号: 6222021234567890123

        账户2:
        户名: 郑十
        身份证: 440301198512121231
        账号: 6222029876543210987
        """
    ]

    try:
        doc = fitz.open()

        for i, page_text in enumerate(test_pages):
            page = doc.new_page()
            rect = fitz.Rect(50, 50, 550, 750)
            page.insert_textbox(rect, page_text, fontsize=11, fontname="helv", align=0)
            print(f"  添加第 {i+1} 页...")

        doc.save(output_path)
        doc.close()

        print(f"\n多页测试PDF创建成功: {output_path}")
        print(f"页数: {len(test_pages)}")
        print(f"文件大小: {os.path.getsize(output_path)} 字节")

        return True

    except Exception as e:
        print(f"创建多页PDF时出错: {str(e)}")
        return False


def main():
    """主函数"""
    print("创建测试PDF文件")
    print("=" * 60)

    # 创建输出目录
    test_dir = "test_pdfs"
    os.makedirs(test_dir, exist_ok=True)

    # 创建单页测试PDF
    single_page = os.path.join(test_dir, "test_single_page.pdf")
    if create_test_pdf(single_page):
        print(f"\n✓ 单页测试PDF: {single_page}")
    else:
        print(f"\n✗ 单页测试PDF创建失败")

    # 创建多页测试PDF
    multi_page = os.path.join(test_dir, "test_multi_page.pdf")
    if create_multipage_pdf(multi_page):
        print(f"\n✓ 多页测试PDF: {multi_page}")
    else:
        print(f"\n✗ 多页测试PDF创建失败")

    # 创建空测试PDF（无身份证号码）
    empty_pdf = os.path.join(test_dir, "test_empty.pdf")
    try:
        doc = fitz.open()
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(50, 50, 550, 750),
                           "此PDF文件不包含任何身份证号码。\n仅供测试使用。",
                           fontsize=14, fontname="helv")
        doc.save(empty_pdf)
        doc.close()
        print(f"\n✓ 空测试PDF: {empty_pdf}")
    except Exception as e:
        print(f"\n✗ 空测试PDF创建失败: {str(e)}")

    print("\n" + "=" * 60)
    print("测试PDF文件创建完成！")
    print(f"文件保存在: {test_dir}/")
    print("\n使用以下命令测试:")
    print(f"  python -m pdf_id_eraser.main --input {test_dir}/test_single_page.pdf")
    print(f"  python -m pdf_id_eraser.main --dir {test_dir} --recursive")
    print(f"  python -m pdf_id_eraser.main --input {test_dir}/test_single_page.pdf --report")

    return 0


if __name__ == "__main__":
    sys.exit(main())