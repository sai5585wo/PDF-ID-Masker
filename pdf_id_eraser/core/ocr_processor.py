"""
OCR处理器
用于扫描型PDF的身份证号码识别
"""

import logging
from typing import List, Tuple, Optional, Dict, Any
from pathlib import Path

# 尝试导入OCR相关库
try:
    import pytesseract
    TESSERACT_AVAILABLE = True
except ImportError:
    TESSERACT_AVAILABLE = False
    pytesseract = None

try:
    import cv2
    import numpy as np
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False
    cv2 = None
    np = None

try:
    import fitz
    PYMUPDF_AVAILABLE = True
except ImportError:
    PYMUPDF_AVAILABLE = False
    fitz = None

from .id_detector import IDDetector


class OCRProcessor:
    """OCR处理器类，用于处理扫描型PDF"""

    def __init__(self, logger: Optional[logging.Logger] = None):
        """
        初始化OCR处理器

        Args:
            logger: 日志记录器
        """
        self.logger = logger or logging.getLogger(__name__)
        self.id_detector = IDDetector(validate_check_digit=False)

        # 检查依赖
        self._check_dependencies()

    def _check_dependencies(self):
        """检查必要的依赖库"""
        if not TESSERACT_AVAILABLE:
            self.logger.warning("pytesseract 未安装，OCR功能将不可用")
            self.logger.info("请运行: pip install pytesseract")

        if not CV2_AVAILABLE:
            self.logger.warning("OpenCV (cv2) 未安装，图像预处理功能将受限")
            self.logger.info("请运行: pip install opencv-python")

        if not PYMUPDF_AVAILABLE:
            self.logger.warning("PyMuPDF (fitz) 未安装，PDF处理功能将不可用")
            self.logger.info("请运行: pip install PyMuPDF")

    def is_available(self) -> bool:
        """检查OCR功能是否可用"""
        return TESSERACT_AVAILABLE and CV2_AVAILABLE and PYMUPDF_AVAILABLE

    def preprocess_image(self, image) ->:
        """
        预处理图像以提高OCR准确率

        Args:
            image: numpy array of the image

        Returns:
            预处理后的图像
        """
        if not CV2_AVAILABLE:
            return image

        try:
            # 转换为灰度图
            if len(image.shape) == 3:
                gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            else:
                gray = image

            # 应用自适应阈值来增强对比度
            thresh = cv2.adaptiveThreshold(
                gray, 255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                11, 2
            )

            # 去噪
            denoised = cv2.fastNlMeansDenoising(thresh, None, 10, 7, 21)

            return denoised
        except Exception as e:
            self.logger.debug(f"图像预处理失败: {str(e)}")
            return image

    def extract_text_from_image(self, image, lang: str = 'chi_sim+eng') -> str:
        """
        从图像中提取文字

        Args:
            image: numpy array of the image
            lang: Tesseract语言代码，默认为简体中文+英文

        Returns:
            提取的文本
        """
        if not TESSERACT_AVAILABLE:
            return ""

        try:
            # 使用pytesseract提取文字
            custom_config = r'--oem 3 --psm 6'
            text = pytesseract.image_to_string(
                image,
                lang=lang,
                config=custom_config
            )
            return text
        except Exception as e:
            self.logger.debug(f"OCR识别失败: {str(e)}")
            return ""

    def detect_ids_in_image(self, image, lang: str = 'chi_sim+eng') -> List[Tuple[str, float]]:
        """
        在图像中检测身份证号码

        Args:
            image: numpy array of the image
            lang: Tesseract语言代码

        Returns:
            列表，每个元素为(身份证号码, 置信度)
        """
        # 预处理图像
        processed = self.preprocess_image(image)

        # 提取文字
        text = self.extract_text_from_image(processed, lang)

        # 检测身份证号码
        ids_with_pos = self.id_detector.detect_ids_with_positions(text)

        # 暂时不计算置信度，直接返回
        return [(id_num, 0.9) for id_num, pos in ids_with_pos]

    def get_image_positions_in_page(self, page, id_number: str) -> List:
        """
        获取身份证号码在页面图像中的位置

        Args:
            page: PyMuPDF page对象
            id_number: 身份证号码

        Returns:
            位置列表
        """
        if not PYMUPDF_AVAILABLE:
            return []

        try:
            # 将页面转换为图像
            mat = fitz.Matrix(2, 2)  # 2x缩放以提高OCR质量
            clip = page.rect
            pix = page.get_pixmap(matrix=mat, clip=clip)
            img_data = pix.tobytes("png")
            import numpy as np
            nparr = np.frombuffer(img_data, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if image is None:
                return []

            # 获取图像尺寸
            height, width = image.shape[:2]

            # 使用pytesseract的字符位置数据
            custom_config = r'--oem 3 --psm 6'
            data = pytesseract.image_to_data(
                image,
                lang='chi_sim+eng',
                config=custom_config,
                output_type=pytesseract.Output.DICT
            )

            positions = []
            n_boxes = len(data['text'])
            id_digits = list(id_number)

            # 查找连续的匹配字符
            i = 0
            while i < n_boxes:
                if data['text'][i].strip() == '' or data['conf'][i] < 60:
                    i += 1
                    continue

                # 检查是否匹配身份证号码的起始
                match_idx = 0
                start_i = i

                for j in range(i, min(i + 20, n_boxes)):
                    if data['text'][j].strip() == '':
                        break
                    if match_idx < len(id_digits) and data['text'][j] == id_digits[match_idx]:
                        match_idx += 1
                    else:
                        break

                # 如果匹配了足够的字符
                if match_idx >= 15:  # 身份证号码至少15位
                    # 计算位置
                    x = data['left'][start_i]
                    y = data['top'][start_i]
                    w = data['left'][j-1] + data['width'][j-1] - x
                    h = data['height'][start_i]

                    positions.append({
                        'x': x,
                        'y': y,
                        'width': w,
                        'height': h,
                        'matched_text': ''.join(data['text'][start_i:j])
                    })

                i = max(i + 1, j)

            return positions

        except Exception as e:
            self.logger.debug(f"获取字符位置失败: {str(e)}")
            return []

    def process_page_with_ocr(self, page, lang: str = 'chi_sim+eng') -> Dict[str, Any]:
        """
        使用OCR处理单个页面

        Args:
            page: PyMuPDF页面对象
            lang: 语言代码

        Returns:
            包含OCR结果的字典
        """
        if not self.is_available():
            return {
                'success': False,
                'error': 'OCR依赖库不可用',
                'ids_found': [],
                'text': ''
            }

        try:
            # 将页面转换为图像
            mat = fitz.Matrix(3, 3)  # 3x缩放以提高OCR质量
            clip = page.rect
            pix = page.get_pixmap(matrix=mat, clip=clip)
            img_data = pix.tobytes("png")

            import numpy as np
            nparr = np.frombuffer(img_data, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if image is None:
                return {
                    'success': False,
                    'error': '无法解码页面图像',
                    'ids_found': [],
                    'text': ''
                }

            # 提取文字
            text = self.extract_text_from_image(image, lang)

            # 检测身份证号码
            ids_found = self.id_detector.detect_ids(text)

            # 获取每个身份证号码的位置
            id_positions = []
            for id_num in ids_found:
                positions = self.get_image_positions_in_page(page, id_num)
                id_positions.append({
                    'id': id_num,
                    'positions': positions
                })

            return {
                'success': True,
                'ids_found': ids_found,
                'id_positions': id_positions,
                'text': text,
                'image': image
            }

        except Exception as e:
            self.logger.error(f"OCR处理页面失败: {str(e)}")
            return {
                'success': False,
                'error': str(e),
                'ids_found': [],
                'text': ''
            }


def test_ocr():
    """测试OCR功能"""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent.parent))

    logger = logging.getLogger(__name__)
    logger.setLevel(logging.INFO)

    if not TESSERACT_AVAILABLE:
        print("pytesseract 不可用，跳过测试")
        return

    print("测试OCR处理器...")

    processor = OCRProcessor(logger=logger)

    if not processor.is_available():
        print("OCR功能不可用，请检查依赖安装")
        return

    # 测试图像预处理
    if CV2_AVAILABLE:
        import numpy as np
        test_image = np.random.randint(0, 255, (100, 200, 3), dtype=np.uint8)
        processed = processor.preprocess_image(test_image)
        print(f"图像预处理测试: {'成功' if processed is not None else '失败'}")

    print("OCR处理器测试完成")


if __name__ == "__main__":
    test_ocr()
