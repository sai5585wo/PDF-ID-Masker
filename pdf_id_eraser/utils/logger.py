"""
日志配置工具
"""

import logging
import sys
from pathlib import Path
from typing import Optional


def setup_logger(
    name: str = "pdf_id_eraser",
    log_level: int = logging.INFO,
    log_file: Optional[str] = None,
    console_output: bool = True
) -> logging.Logger:
    """
    设置并返回配置好的日志记录器

    Args:
        name: 日志记录器名称
        log_level: 日志级别
        log_file: 日志文件路径（可选）
        console_output: 是否输出到控制台

    Returns:
        配置好的日志记录器
    """
    logger = logging.getLogger(name)

    # 避免重复添加处理器
    if logger.handlers:
        return logger

    logger.setLevel(log_level)

    # 日志格式
    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # 控制台处理器
    if console_output:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(log_level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    # 文件处理器
    if log_file:
        try:
            # 确保日志目录存在
            log_path = Path(log_file)
            log_path.parent.mkdir(parents=True, exist_ok=True)

            file_handler = logging.FileHandler(log_file, encoding='utf-8')
            file_handler.setLevel(log_level)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except (OSError, PermissionError) as e:
            logger.warning(f"无法创建日志文件 {log_file}: {e}")

    return logger


class ProgressLogger:
    """进度日志记录器"""

    def __init__(self, logger: logging.Logger, total: int, description: str = "处理"):
        """
        初始化进度日志记录器

        Args:
            logger: 基础日志记录器
            total: 总任务数
            description: 任务描述
        """
        self.logger = logger
        self.total = total
        self.description = description
        self.current = 0
        self.start_time = None

    def start(self):
        """开始记录进度"""
        import time
        self.start_time = time.time()
        self.logger.info(f"开始{self.description}，共 {self.total} 个任务")

    def update(self, count: int = 1, message: str = ""):
        """
        更新进度

        Args:
            count: 完成的任务数
            message: 附加消息
        """
        self.current += count
        percentage = (self.current / self.total) * 100

        status_msg = f"{self.description}进度：{self.current}/{self.total} ({percentage:.1f}%)"
        if message:
            status_msg += f" - {message}"

        self.logger.info(status_msg)

    def complete(self, message: str = ""):
        """
        标记任务完成

        Args:
            message: 完成消息
        """
        import time
        if self.start_time:
            elapsed = time.time() - self.start_time
            time_msg = f"耗时 {elapsed:.2f} 秒"
        else:
            time_msg = ""

        complete_msg = f"{self.description}完成。共处理 {self.current}/{self.total} 个任务"
        if time_msg:
            complete_msg += f"，{time_msg}"
        if message:
            complete_msg += f" - {message}"

        self.logger.info(complete_msg)

    def error(self, message: str, exception: Optional[Exception] = None):
        """
        记录错误

        Args:
            message: 错误消息
            exception: 异常对象（可选）
        """
        error_msg = f"{self.description}错误：{message}"
        if exception:
            error_msg += f" - {type(exception).__name__}: {str(exception)}"
        self.logger.error(error_msg)


# 全局默认日志记录器
_default_logger = None


def get_default_logger() -> logging.Logger:
    """
    获取默认日志记录器

    Returns:
        默认日志记录器
    """
    global _default_logger
    if _default_logger is None:
        _default_logger = setup_logger()
    return _default_logger


def test_logger():
    """测试日志功能"""
    print("测试日志功能：")

    # 创建测试日志记录器
    test_logger = setup_logger("test_logger", logging.DEBUG)

    # 测试不同级别的日志
    test_logger.debug("调试信息")
    test_logger.info("普通信息")
    test_logger.warning("警告信息")
    test_logger.error("错误信息")

    # 测试进度日志
    print("\n测试进度日志：")
    progress = ProgressLogger(test_logger, total=10, description="测试任务")
    progress.start()
    for i in range(10):
        progress.update(1, f"任务 {i+1}")
    progress.complete("所有任务完成")

    print("日志测试完成")


if __name__ == "__main__":
    test_logger()