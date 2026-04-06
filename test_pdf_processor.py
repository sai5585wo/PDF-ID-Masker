#!/usr/bin/env python3
"""
测试PDF处理器
"""

import sys
import os
import tempfile
from pathlib import Path

# 添加项目根目录到Python路径
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from pdf_id_eraser.core.pdf_processor import PDFProcessor
from pdf_id_eraser.utils.logger import setup_logger


def test_basic_functionality():
    """测试基本功能"""
    print("测试PDF处理器基本功能")
    print("=" * 60)

    # 设置日志
    logger = setup_logger("test", log_level="INFO")

    # 创建处理器
    processor = PDFProcessor(logger=logger)

    # 测试1: 检测不存在的文件
    print("\n1. 测试不存在的文件:")
    result = processor.detect_ids_in_pdf("/nonexistent/file.pdf")
    print(f"   结果: {'成功' if result['success'] else '失败'}")
    print(f"   消息: {result.get('error', 'N/A')}")

    # 测试2: 检测非PDF文件（当前脚本）
    print("\n2. 测试非PDF文件:")
    result = processor.detect_ids_in_pdf(__file__)
    print(f"   结果: {'成功' if result['success'] else '失败'}")
    print(f"   消息: {result.get('error', 'N/A')}")

    # 测试3: 处理不存在的文件
    print("\n3. 测试process_file（不存在的文件）:")
    result = processor.process_file("/nonexistent/file.pdf")
    print(f"   结果: {'成功' if result['success'] else '失败'}")
    print(f"   消息: {result.get('error', result.get('message', 'N/A'))}")

    # 测试4: 处理非PDF文件
    print("\n4. 测试process_file（非PDF文件）:")
    result = processor.process_file(__file__)
    print(f"   结果: {'成功' if result['success'] else '失败'}")
    print(f"   消息: {result.get('error', result.get('message', 'N/A'))}")

    print("\n" + "=" * 60)
    print("基本功能测试完成")


def test_processor_methods():
    """测试处理器方法"""
    print("\n\n测试处理器方法")
    print("=" * 60)

    logger = setup_logger("test_methods", log_level="INFO")
    processor = PDFProcessor(logger=logger)

    # 测试依赖检查
    print("\n1. 依赖检查:")
    processor._check_dependencies()

    # 测试选项
    print("\n2. 处理器选项:")
    print(f"   脱敏字符: {processor.options['mask_char']}")
    print(f"   脱敏位数: {processor.options['mask_length']}")
    print(f"   输出后缀: {processor.options['output_suffix']}")
    print(f"   仅报告模式: {processor.options['report_only']}")

    print("\n" + "=" * 60)
    print("方法测试完成")


def test_detector_integration():
    """测试与ID检测器的集成"""
    print("\n\n测试ID检测器集成")
    print("=" * 60)

    logger = setup_logger("test_detector", log_level="INFO")

    # 创建包含身份证号码的测试文本
    test_text = """
    测试身份证号码:
    用户1: 110101199003071234
    用户2: 44030119851212123X
    无效号码: 123456789012345678
    """

    # 直接测试ID检测器
    from pdf_id_eraser.core.id_detector import IDDetector

    print("\n1. 直接测试ID检测器:")
    detector = IDDetector(validate_check_digit=False)
    ids = detector.detect_ids(test_text)
    print(f"   在测试文本中检测到 {len(ids)} 个身份证号码:")
    for id_num in ids:
        print(f"     - {id_num}")

    # 测试带位置的检测
    print("\n2. 测试带位置的检测:")
    ids_with_pos = detector.detect_ids_with_positions(test_text)
    for id_num, (start, end) in ids_with_pos:
        print(f"     - {id_num} 位置: {start}-{end}")
        print(f"       上下文: ...{test_text[max(0, start-10):end+10]}...")

    # 测试脱敏
    print("\n3. 测试脱敏功能:")
    for id_num in ids:
        masked = detector.mask_id(id_num)
        print(f"     - {id_num} -> {masked}")

    print("\n" + "=" * 60)
    print("ID检测器集成测试完成")


def main():
    """主测试函数"""
    print("PDF处理器测试套件")
    print("=" * 60)

    try:
        test_basic_functionality()
        test_processor_methods()
        test_detector_integration()

        print("\n" + "=" * 60)
        print("所有测试完成！")
        print("\n注意: 需要实际的PDF文件来测试完整的PDF处理功能。")
        print("可以创建一个包含身份证号码的PDF文件进行测试。")

        return 0

    except Exception as e:
        print(f"\n测试过程中发生错误: {str(e)}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())