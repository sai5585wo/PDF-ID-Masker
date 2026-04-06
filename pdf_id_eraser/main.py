#!/usr/bin/env python3
"""
PDF身份证号码擦除工具 - 主程序入口

命令行界面工具，用于检测和脱敏PDF文件中的中国身份证号码。
支持单个文件和批量目录处理。
"""

import argparse
import sys
import os
import logging
from pathlib import Path
from typing import Optional, List

# 添加项目根目录到Python路径，确保模块导入正确
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root.parent))

from pdf_id_eraser.core.pdf_processor import PDFProcessor
from pdf_id_eraser.utils.logger import setup_logger, get_default_logger
from pdf_id_eraser.utils.file_utils import FileUtils
from pdf_id_eraser.utils.validation import ValidationUtils


class PDFIDEraserCLI:
    """PDF身份证号码擦除工具命令行界面"""

    def __init__(self):
        """初始化CLI"""
        self.parser = self._create_parser()
        self.logger = get_default_logger()

    def _create_parser(self) -> argparse.ArgumentParser:
        """创建命令行参数解析器"""
        parser = argparse.ArgumentParser(
            description="PDF身份证号码擦除工具 - 检测和脱敏PDF文件中的中国身份证号码",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="""
使用示例:
  %(prog)s --input document.pdf                    # 检测单个文件
  %(prog)s --input document.pdf --output out.pdf   # 检测并指定输出文件
  %(prog)s --dir ./documents --recursive           # 批量处理目录
  %(prog)s --input doc.pdf --mask                  # 脱敏处理（第二阶段功能）
  %(prog)s --input doc.pdf --verbose               # 详细输出模式
  %(prog)s --input doc.pdf --validate              # 验证身份证校验位
            """.strip()
        )

        # 输入选项组
        input_group = parser.add_mutually_exclusive_group(required=True)
        input_group.add_argument(
            "--input", "-i",
            type=str,
            help="输入PDF文件路径"
        )
        input_group.add_argument(
            "--dir", "-d",
            type=str,
            help="输入目录路径（处理目录中的所有PDF文件）"
        )

        # 输出选项
        parser.add_argument(
            "--output", "-o",
            type=str,
            help="输出文件路径（单个文件处理时使用）"
        )
        parser.add_argument(
            "--output-dir", "-O",
            type=str,
            help="输出目录路径（目录处理时使用）"
        )

        # 处理选项
        parser.add_argument(
            "--mask", "-m",
            action="store_true",
            help="执行脱敏处理（将检测到的身份证号码替换为*）"
        )
        parser.add_argument(
            "--recursive", "-r",
            action="store_true",
            help="递归处理子目录（与--dir一起使用）"
        )
        parser.add_argument(
            "--validate",
            action="store_true",
            help="验证身份证号码校验位（更严格但更慢）"
        )

        # 输出控制选项
        parser.add_argument(
            "--verbose", "-v",
            action="store_true",
            help="详细输出模式，显示更多处理信息"
        )
        parser.add_argument(
            "--quiet", "-q",
            action="store_true",
            help="安静模式，只显示错误和关键信息"
        )
        parser.add_argument(
            "--report",
            action="store_true",
            help="生成详细报告（输出到控制台）"
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help="以JSON格式输出结果"
        )

        # 其他选项
        parser.add_argument(
            "--config",
            type=str,
            help="配置文件路径（JSON格式）"
        )
        parser.add_argument(
            "--version",
            action="version",
            version="%(prog)s 1.0.0"
        )

        return parser

    def parse_args(self, args: Optional[List[str]] = None) -> argparse.Namespace:
        """解析命令行参数"""
        return self.parser.parse_args(args)

    def setup_logging(self, args: argparse.Namespace) -> None:
        """根据参数设置日志级别"""
        if args.quiet:
            log_level = logging.WARNING
        elif args.verbose:
            log_level = logging.DEBUG
        else:
            log_level = logging.INFO

        # 重新配置日志记录器
        # 注意：这里我们创建新的日志记录器，而不是修改全局的
        self.logger = setup_logger("pdf_id_eraser", log_level=log_level)

    def validate_args(self, args: argparse.Namespace) -> bool:
        """验证命令行参数"""
        # 验证输入文件
        if args.input:
            is_valid, message = ValidationUtils.is_valid_file_path(args.input, check_exists=True)
            if not is_valid:
                self.logger.error(f"输入文件无效: {message}")
                return False

            # 检查是否为PDF文件
            if not FileUtils.is_pdf_file(args.input):
                self.logger.error(f"输入文件不是PDF格式: {args.input}")
                return False

            # 如果指定了输出文件，验证输出路径
            if args.output:
                is_valid, message = ValidationUtils.is_valid_output_path(args.output, args.input)
                if not is_valid:
                    self.logger.error(f"输出文件路径无效: {message}")
                    return False

        # 验证输入目录
        if args.dir:
            is_valid, message = ValidationUtils.is_valid_directory(args.dir)
            if not is_valid:
                self.logger.error(f"输入目录无效: {message}")
                return False

            # 如果指定了输出目录，验证输出目录
            if args.output_dir:
                is_valid, message = ValidationUtils.is_valid_directory(args.output_dir)
                if not is_valid:
                    self.logger.error(f"输出目录无效: {message}")
                    return False
                # 确保输出目录存在
                FileUtils.ensure_directory(args.output_dir)

        # 检查参数组合
        if args.output and args.dir:
            self.logger.warning("--output 参数与 --dir 参数同时使用，--output 将被忽略")

        if args.output_dir and args.input:
            self.logger.warning("--output-dir 参数与 --input 参数同时使用，--output-dir 将被忽略")

        return True

    def print_header(self) -> None:
        """打印程序标题"""
        print("=" * 60)
        print("PDF身份证号码擦除工具")
        print("自动检测并脱敏PDF文件中的中国身份证号码")
        print("=" * 60)

    def print_summary(self, result: dict) -> None:
        """打印处理摘要"""
        print("\n" + "=" * 60)
        print("处理完成摘要")
        print("=" * 60)

        if 'input_path' in result:
            print(f"输入文件: {result['input_path']}")
            if result.get('output_path'):
                print(f"输出文件: {result['output_path']}")

        if 'input_dir' in result:
            print(f"输入目录: {result['input_dir']}")
            if result.get('output_dir'):
                print(f"输出目录: {result['output_dir']}")

        if 'total_files' in result:
            print(f"处理文件数: {result['total_files']}")
            print(f"成功文件数: {result.get('successful_files', 0)}")
            print(f"失败文件数: {result.get('failed_files', 0)}")

        if 'detection_result' in result:
            detection = result['detection_result']
            print(f"总页数: {detection.get('total_pages', 'N/A')}")
            print(f"检测到身份证号码总数: {detection.get('total_ids', 0)}")
            print(f"唯一身份证号码数: {detection.get('unique_ids', 0)}")

        if 'message' in result:
            print(f"\n结果: {result['message']}")

        print("=" * 60)

    def print_detailed_report(self, result: dict) -> None:
        """打印详细报告"""
        if 'detection_result' not in result:
            return

        detection = result['detection_result']
        if not detection.get('detected_ids'):
            print("\n未检测到身份证号码。")
            return

        print("\n详细检测报告:")
        print("-" * 60)

        # 显示检测到的身份证号码
        print(f"检测到的身份证号码 ({detection['unique_ids']} 个唯一):")
        for i, id_num in enumerate(detection['unique_detected_ids'], 1):
            print(f"  {i:2d}. {id_num}")

        # 按页面显示结果
        print(f"\n按页面统计:")
        for page_result in detection['page_results']:
            if page_result['id_count'] > 0:
                print(f"  第 {page_result['page_number']:3d} 页: {page_result['id_count']} 个身份证号码")

        print("-" * 60)

    def print_json_result(self, result: dict) -> None:
        """以JSON格式输出结果"""
        import json
        print(json.dumps(result, ensure_ascii=False, indent=2))

    def run(self, args: Optional[List[str]] = None) -> int:
        """运行命令行工具"""
        try:
            # 解析参数
            parsed_args = self.parse_args(args)

            # 设置日志
            import logging
            self.setup_logging(parsed_args)

            # 打印标题
            if not parsed_args.quiet and not parsed_args.json:
                self.print_header()

            # 验证参数
            if not self.validate_args(parsed_args):
                return 1

            # 准备配置
            config = {
                'validate_check_digit': parsed_args.validate,
            }

            # 创建PDF处理器
            processor = PDFProcessor(config=config, logger=self.logger)

            # 执行处理
            if parsed_args.input:
                self.logger.info(f"处理单个文件: {parsed_args.input}")

                result = processor.process_file(
                    input_path=parsed_args.input,
                    output_path=parsed_args.output,
                    mask=parsed_args.mask
                )

            elif parsed_args.dir:
                self.logger.info(f"处理目录: {parsed_args.dir} (递归: {parsed_args.recursive})")

                result = processor.process_directory(
                    input_dir=parsed_args.dir,
                    output_dir=parsed_args.output_dir,
                    recursive=parsed_args.recursive,
                    mask=parsed_args.mask
                )

            else:
                self.logger.error("必须指定输入文件(--input)或输入目录(--dir)")
                return 1

            # 输出结果
            if parsed_args.json:
                self.print_json_result(result)
            else:
                self.print_summary(result)
                if parsed_args.report and result.get('success', False):
                    self.print_detailed_report(result)

            # 返回退出码
            return 0 if result.get('success', False) else 1

        except KeyboardInterrupt:
            self.logger.info("程序被用户中断")
            return 130
        except Exception as e:
            self.logger.error(f"程序执行出错: {str(e)}", exc_info=parsed_args.verbose if 'parsed_args' in locals() else False)
            return 1


def main():
    """主函数"""
    cli = PDFIDEraserCLI()
    return cli.run()


if __name__ == "__main__":
    sys.exit(main())