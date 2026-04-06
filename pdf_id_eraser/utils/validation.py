"""
验证工具
"""

import re
from pathlib import Path
from typing import Tuple, Optional


class ValidationUtils:
    """验证工具类"""

    @staticmethod
    def is_valid_filename(filename: str) -> Tuple[bool, str]:
        """
        验证文件名是否有效

        Args:
            filename: 文件名

        Returns:
            (是否有效, 错误信息)
        """
        if not filename or not filename.strip():
            return False, "文件名为空"

        # 检查长度
        if len(filename) > 255:
            return False, "文件名过长（超过255字符）"

        # 检查非法字符（Windows和Unix通用）
        illegal_chars = r'[<>:"/\\|?*\x00-\x1f]'
        if re.search(illegal_chars, filename):
            return False, "文件名包含非法字符"

        # 检查保留文件名（Windows）
        windows_reserved = [
            "CON", "PRN", "AUX", "NUL",
            "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
            "LPT1", "LPT2", "PT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
        ]
        name_without_ext = Path(filename).stem.upper()
        if name_without_ext in windows_reserved:
            return False, "文件名是系统保留名称"

        # 检查以点开头或结尾
        if filename.startswith(".") or filename.endswith("."):
            return False, "文件名不能以点开头或结尾"

        # 检查连续的点
        if ".." in filename:
            return False, "文件名不能包含连续的点"

        return True, "文件名有效"

    @staticmethod
    def is_valid_directory(path: str) -> Tuple[bool, str]:
        """
        验证目录路径是否有效

        Args:
            path: 目录路径

        Returns:
            (是否有效, 错误信息)
        """
        if not path or not path.strip():
            return False, "目录路径为空"

        try:
            path_obj = Path(path)
            # 检查路径是否包含非法字符
            for part in path_obj.parts:
                # 跳过根目录、空目录、当前目录和父目录
                if part in ("", ".", "..", "/"):
                    continue
                valid, msg = ValidationUtils.is_valid_filename(part)
                if not valid:
                    return False, f"路径部分无效：{part} - {msg}"

            # 检查路径长度（粗略检查）
            if len(str(path_obj)) > 4096:
                return False, "路径过长"

            return True, "目录路径有效"
        except (ValueError, OSError) as e:
            return False, f"路径无效：{str(e)}"

    @staticmethod
    def is_valid_file_path(file_path: str, check_exists: bool = False) -> Tuple[bool, str]:
        """
        验证文件路径是否有效

        Args:
            file_path: 文件路径
            check_exists: 是否检查文件存在

        Returns:
            (是否有效, 错误信息)
        """
        if not file_path or not file_path.strip():
            return False, "文件路径为空"

        try:
            path_obj = Path(file_path)

            # 验证目录部分
            if path_obj.parent:
                valid, msg = ValidationUtils.is_valid_directory(str(path_obj.parent))
                if not valid:
                    return False, f"目录部分无效：{msg}"

            # 验证文件名部分
            if path_obj.name:
                valid, msg = ValidationUtils.is_valid_filename(path_obj.name)
                if not valid:
                    return False, f"文件名无效：{msg}"
            else:
                return False, "文件名不能为空"

            # 检查文件是否存在
            if check_exists and not path_obj.exists():
                return False, "文件不存在"

            return True, "文件路径有效"
        except (ValueError, OSError) as e:
            return False, f"文件路径无效：{str(e)}"

    @staticmethod
    def is_valid_output_path(output_path: str, input_path: Optional[str] = None) -> Tuple[bool, str]:
        """
        验证输出路径是否有效

        Args:
            output_path: 输出文件路径
            input_path: 输入文件路径（用于检查是否相同）

        Returns:
            (是否有效, 错误信息)
        """
        # 基本验证
        valid, msg = ValidationUtils.is_valid_file_path(output_path, check_exists=False)
        if not valid:
            return False, msg

        # 检查输出路径是否与输入路径相同
        if input_path:
            try:
                input_obj = Path(input_path).resolve()
                output_obj = Path(output_path).resolve()
                if input_obj == output_obj:
                    return False, "输出路径不能与输入路径相同"
            except (ValueError, OSError):
                pass  # 如果无法解析路径，跳过此检查

        # 检查父目录是否可写（如果存在）
        output_dir = Path(output_path).parent
        if output_dir.exists():
            try:
                # 尝试创建测试文件检查写入权限
                test_file = output_dir / ".write_test"
                test_file.touch()
                test_file.unlink()
            except (OSError, PermissionError):
                return False, "输出目录不可写"

        return True, "输出路径有效"

    @staticmethod
    def validate_chinese_id_card(id_number: str, strict: bool = False) -> Tuple[bool, str]:
        """
        验证中国身份证号码

        Args:
            id_number: 身份证号码
            strict: 是否严格验证（包括校验位）

        Returns:
            (是否有效, 错误信息)
        """
        if not id_number:
            return False, "身份证号码为空"

        # 基本长度检查
        if len(id_number) != 18:
            return False, "身份证号码长度必须为18位"

        # 格式检查（前17位为数字，最后一位为数字或X）
        if not re.match(r'^\d{17}[\dXx]$', id_number):
            return False, "身份证号码格式无效（前17位必须为数字，第18位为数字或X）"

        # 地区码检查（前6位）
        area_code = id_number[:6]
        # 简单检查：地区码应为数字，且第一位不能为0
        if area_code[0] == '0':
            return False, "地区码第一位不能为0"

        # 出生日期检查（7-14位）
        birth_date = id_number[6:14]
        try:
            year = int(birth_date[0:4])
            month = int(birth_date[4:6])
            day = int(birth_date[6:8])

            # 年份范围检查（1900-当前年份）
            import datetime
            current_year = datetime.datetime.now().year
            if year < 1900 or year > current_year:
                return False, f"出生年份 {year} 无效"

            # 月份检查
            if month < 1 or month > 12:
                return False, f"出生月份 {month} 无效"

            # 日期检查（简单检查）
            if day < 1 or day > 31:
                return False, f"出生日期 {day} 无效"

            # 更精确的日期检查（考虑月份天数）
            try:
                datetime.datetime(year, month, day)
            except ValueError:
                return False, f"出生日期 {year}-{month:02d}-{day:02d} 无效"

        except ValueError:
            return False, "出生日期部分不是有效数字"

        if strict:
            # 校验位验证（需要从id_detector导入）
            try:
                from ..core.id_detector import IDDetector
                detector = IDDetector(validate_check_digit=True)
                if not detector._validate_check_digit(id_number):
                    return False, "身份证号码校验位不正确"
            except (ImportError, ValueError):
                # 如果无法导入，跳过校验位检查
                pass

        return True, "身份证号码格式正确"


def test_validation():
    """测试验证功能"""
    print("测试验证工具：")

    # 测试文件名验证
    test_cases = [
        ("正常文件.pdf", True),
        ("包含<非法字符>.txt", False),
        ("CON.txt", False),  # Windows保留名
        ("very_long_filename_" + "a" * 240 + ".txt", True),  # 接近255字符
        ("a" * 300 + ".txt", False),  # 超过255字符
        (".hidden", False),  # 以点开头
        ("正常.", False),  # 以点结尾
    ]

    for filename, expected_valid in test_cases:
        valid, msg = ValidationUtils.is_valid_filename(filename)
        status = "✓" if valid == expected_valid else "✗"
        print(f"{status} 文件名 '{filename}'：{msg} (预期：{'有效' if expected_valid else '无效'})")

    # 测试身份证验证
    print("\n测试身份证验证：")
    id_cases = [
        ("110101199003071234", True),  # 格式正确（校验位可能不对）
        ("123456789012345678", False),  # 格式可能正确，但地区码无效
        ("110101199013071234", False),  # 无效月份
        ("110101199002301234", False),  # 无效日期（2月30日）
        ("123", False),  # 太短
        ("1234567890123456789", False),  # 太长
        ("11010119900307123X", True),  # 最后一位是X
    ]

    for id_num, expected_valid in id_cases:
        valid, msg = ValidationUtils.validate_chinese_id_card(id_num, strict=False)
        status = "✓" if valid == expected_valid else "✗"
        print(f"{status} 身份证 '{id_num}'：{msg} (预期：{'有效' if expected_valid else '无效'})")

    # 测试文件路径验证
    print("\n测试文件路径验证：")
    path_cases = [
        ("/正常/路径/文件.pdf", True),
        ("/包含<非法>/文件.txt", False),
        ("", False),  # 空路径
    ]

    for path, expected_valid in path_cases:
        valid, msg = ValidationUtils.is_valid_file_path(path, check_exists=False)
        status = "✓" if valid == expected_valid else "✗"
        print(f"{status} 文件路径 '{path}'：{msg} (预期：{'有效' if expected_valid else '无效'})")


if __name__ == "__main__":
    test_validation()