"""
文件操作工具
"""

import os
import shutil
from pathlib import Path
from typing import List, Optional, Tuple
import hashlib


class FileUtils:
    """文件操作工具类"""

    @staticmethod
    def ensure_directory(directory: str) -> str:
        """
        确保目录存在，如果不存在则创建

        Args:
            directory: 目录路径

        Returns:
            目录路径
        """
        Path(directory).mkdir(parents=True, exist_ok=True)
        return directory

    @staticmethod
    def get_file_size(file_path: str) -> int:
        """
        获取文件大小（字节）

        Args:
            file_path: 文件路径

        Returns:
            文件大小（字节）
        """
        try:
            return os.path.getsize(file_path)
        except (OSError, FileNotFoundError):
            return 0

    @staticmethod
    def get_file_extension(file_path: str) -> str:
        """
        获取文件扩展名（小写，不带点）

        Args:
            file_path: 文件路径

        Returns:
            文件扩展名
        """
        return Path(file_path).suffix.lower().lstrip(".")

    @staticmethod
    def is_pdf_file(file_path: str) -> bool:
        """
        检查文件是否为PDF

        Args:
            file_path: 文件路径

        Returns:
            是否为PDF文件
        """
        return FileUtils.get_file_extension(file_path) == "pdf"

    @staticmethod
    def get_output_filename(input_path: str, suffix: str = "_脱敏") -> str:
        """
        生成输出文件名（原文件名 + 后缀）

        Args:
            input_path: 输入文件路径
            suffix: 要添加的后缀

        Returns:
            输出文件名
        """
        path = Path(input_path)
        # 获取文件名（不带扩展名）
        stem = path.stem
        # 添加后缀和扩展名
        output_name = f"{stem}{suffix}{path.suffix}"
        return str(path.parent / output_name)

    @staticmethod
    def find_available_filename(file_path: str) -> str:
        """
        如果文件已存在，找到可用的文件名（添加数字后缀）

        Args:
            file_path: 原始文件路径

        Returns:
            可用的文件路径
        """
        path = Path(file_path)
        if not path.exists():
            return file_path

        # 如果文件已存在，尝试添加数字后缀
        counter = 1
        while True:
            new_name = f"{path.stem}_{counter}{path.suffix}"
            new_path = path.parent / new_name
            if not new_path.exists():
                return str(new_path)
            counter += 1

    @staticmethod
    def safe_delete(file_path: str) -> bool:
        """
        安全删除文件

        Args:
            file_path: 文件路径

        Returns:
            是否成功删除
        """
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
                return True
        except (OSError, PermissionError):
            pass
        return False

    @staticmethod
    def calculate_file_hash(file_path: str, algorithm: str = "md5") -> Optional[str]:
        """
        计算文件哈希值

        Args:
            file_path: 文件路径
            algorithm: 哈希算法（md5, sha1, sha256）

        Returns:
            哈希值字符串，出错返回None
        """
        try:
            hash_func = getattr(hashlib, algorithm)()
            with open(file_path, "rb") as f:
                # 分块读取大文件
                for chunk in iter(lambda: f.read(4096), b""):
                    hash_func.update(chunk)
            return hash_func.hexdigest()
        except (OSError, AttributeError, FileNotFoundError):
            return None

    @staticmethod
    def list_pdf_files(directory: str, recursive: bool = False) -> List[str]:
        """
        列出目录中的PDF文件

        Args:
            directory: 目录路径
            recursive: 是否递归搜索子目录

        Returns:
            PDF文件路径列表
        """
        pdf_files = []
        dir_path = Path(directory)

        if not dir_path.is_dir():
            return pdf_files

        if recursive:
            # 递归搜索
            pattern = "**/*.pdf"
        else:
            # 只搜索当前目录
            pattern = "*.pdf"

        for pdf_path in dir_path.glob(pattern):
            if pdf_path.is_file():
                pdf_files.append(str(pdf_path))

        return sorted(pdf_files)

    @staticmethod
    def validate_pdf_file(file_path: str) -> Tuple[bool, str]:
        """
        验证PDF文件是否有效

        Args:
            file_path: 文件路径

        Returns:
            (是否有效, 错误信息)
        """
        # 检查文件是否存在
        if not os.path.exists(file_path):
            return False, "文件不存在"

        # 检查文件是否可读
        if not os.access(file_path, os.R_OK):
            return False, "文件不可读"

        # 检查文件大小
        file_size = FileUtils.get_file_size(file_path)
        if file_size == 0:
            return False, "文件为空"

        # 检查是否为PDF文件
        if not FileUtils.is_pdf_file(file_path):
            return False, "文件不是PDF格式"

        # 这里可以添加更多PDF格式验证
        # 例如尝试用PyMuPDF打开文件

        return True, "文件有效"

    @staticmethod
    def copy_file(source: str, destination: str, overwrite: bool = False) -> bool:
        """
        复制文件

        Args:
            source: 源文件路径
            destination: 目标文件路径
            overwrite: 是否覆盖已存在的文件

        Returns:
            是否成功复制
        """
        try:
            if not overwrite and os.path.exists(destination):
                return False

            shutil.copy2(source, destination)
            return True
        except (OSError, shutil.Error):
            return False


def test_file_utils():
    """测试文件工具类"""
    print("测试FileUtils类：")

    # 测试目录创建
    test_dir = "./test_directory"
    FileUtils.ensure_directory(test_dir)
    print(f"创建目录：{test_dir}，存在：{os.path.exists(test_dir)}")

    # 测试输出文件名生成
    test_file = "/path/to/document.pdf"
    output_name = FileUtils.get_output_filename(test_file)
    print(f"输出文件名：{output_name}")

    # 测试可用文件名查找
    existing_file = "./test_directory/test.txt"
    # 先创建文件
    with open(existing_file, "w") as f:
        f.write("test")
    available_name = FileUtils.find_available_filename(existing_file)
    print(f"可用文件名：{available_name}")

    # 测试PDF验证
    test_pdf = __file__  # 当前文件，不是PDF
    is_valid, message = FileUtils.validate_pdf_file(test_pdf)
    print(f"PDF验证（非PDF）：{is_valid}，消息：{message}")

    # 测试文件哈希
    hash_value = FileUtils.calculate_file_hash(__file__)
    print(f"文件哈希值：{hash_value}")

    # 清理测试文件
    if os.path.exists(existing_file):
        os.remove(existing_file)
    if os.path.exists(test_dir):
        os.rmdir(test_dir)


if __name__ == "__main__":
    test_file_utils()