"""
PDF处理器
用于处理PDF文件中的身份证号码检测和脱敏
"""

import os
import re
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Dict, Tuple, Optional, Any, Union, Set
import logging

# 尝试导入PDF处理库
try:
    import fitz  # PyMuPDF
    PYMUPDF_AVAILABLE = True
except ImportError:
    PYMUPDF_AVAILABLE = False
    fitz = None

try:
    import pdfplumber
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    PDFPLUMBER_AVAILABLE = False
    pdfplumber = None

# 尝试导入OCR库
try:
    import pytesseract
    import cv2
    import numpy as np
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False
    pytesseract = None
    cv2 = None
    np = None

from .id_detector import IDDetector
from ..utils.logger import get_default_logger, ProgressLogger
from ..utils.file_utils import FileUtils
from ..utils.validation import ValidationUtils

# 页内出现下列短语时，即使文本较长也对该页做整页 OCR（正文中嵌入证件扫描图常见）
DEFAULT_OCR_FORCE_KEYWORDS = (
    '证件号码',
    '公民身份号码',
    '身份证号码',
    '社会保险个人缴费',
    '参保人姓名',
    '二代身份证',
    '法定代表人身份证明',
)


class PageImageCache:
    """
    页面图像缓存管理器 - 确保每页PDF只渲染一次
    所有需要图像数据的操作共享缓存
    """

    def __init__(self, render_scale: float = 3.0):
        self.render_scale = render_scale
        self._cache: Dict[int, Tuple[np.ndarray, fitz.Pixmap]] = {}  # page_number -> (image, pixmap)

    def get_page_image(self, page, page_num: int) -> Optional[np.ndarray]:
        """获取页面图像（渲染一次后缓存）"""
        if page_num in self._cache:
            return self._cache[page_num][0]

        try:
            mat = fitz.Matrix(self.render_scale, self.render_scale)
            pix = page.get_pixmap(matrix=mat)
            img_data = pix.tobytes("png")
            nparr = np.frombuffer(img_data, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if image is not None:
                self._cache[page_num] = (image, pix)
            return image
        except Exception:
            return None

    def get_page_pixmap(self, page, page_num: int) -> Optional[fitz.Pixmap]:
        """获取页面Pixmap（渲染一次后缓存）"""
        if page_num in self._cache:
            return self._cache[page_num][1]

        # 触发图像渲染（会同时填充pixmap到缓存）
        self.get_page_image(page, page_num)
        return self._cache.get(page_num, (None, None))[1]

    def get_image_dimensions(self, page_num: int) -> Tuple[int, int]:
        """获取缓存图像的尺寸"""
        if page_num in self._cache:
            img, _ = self._cache[page_num]
            return img.shape[1], img.shape[0]  # width, height
        return 0, 0

    def clear(self):
        """清空缓存"""
        self._cache.clear()


class FastOCR:
    """
    快速OCR配置 - 针对身份证号码优化
    - 字符白名单：仅数字和X
    - PSM 6：假设单行文本
    - 禁用不必要的布局分析
    """

    # 身份证号码OCR专用的快速配置
    FAST_CONFIG = r'--oem 3 --psm 6 -c tessedit_char_whitelist=0123456789Xx'

    # 备用配置（用于多模式融合）
    VARIANT_CONFIGS = (
        r'--oem 3 --psm 6 -c tessedit_char_whitelist=0123456789Xx',
        r'--oem 3 --psm 7 -c tessedit_char_whitelist=0123456789Xx',
    )


class PDFProcessor:
    """PDF处理器类"""

    def __init__(self, config: Optional[Dict] = None, logger: Optional[logging.Logger] = None):
        """
        初始化PDF处理器

        Args:
            config: 配置字典
            logger: 日志记录器
        """
        self.config = config or {}
        self.logger = logger or get_default_logger()

        # 初始化身份证检测器
        self.id_detector = IDDetector(
            validate_check_digit=self.config.get('validate_check_digit', False)
        )

        # 是否启用OCR
        self.enable_ocr = self.config.get('enable_ocr', True)

        # 检查PDF库是否可用
        self._check_dependencies()

        # 处理选项
        self.options = {
            'mask_char': self.config.get('mask_char', '*'),
            'mask_length': self.config.get('mask_length', 8),  # 脱敏位数
            'output_suffix': self.config.get('output_suffix', '_脱敏'),
            'report_only': self.config.get('report_only', True),  # 第一阶段只报告不修改
        }
        self.ocr_text_length_threshold = self.config.get('ocr_text_length_threshold', 50)
        # 为 True 时对所有页跑 OCR，可发现长文本页扫描图中的身份证（大文件较慢）
        self.ocr_supplement_long_pages = self.config.get('ocr_supplement_long_pages', False)
        self.ocr_force_keywords = tuple(
            self.config.get('ocr_force_keywords', DEFAULT_OCR_FORCE_KEYWORDS)
        )
        # 整页渲染 OCR 时的倍率，略提高有利于证件小号数字
        self.ocr_render_scale = float(self.config.get('ocr_render_scale', 3.0))
        # 长边超过此像素时，除整图外再对 2×2 分块做 OCR（整页证件拼图常漏检下半区同一号码）
        self.ocr_tile_min_side_px = int(self.config.get('ocr_tile_min_side_px', 900))
        # 「附：身份证」类页面：标题占上方，四张证不在几何四等分角上；用上下行槽位补裁剪（相对宽高比例）
        self.ocr_layout_slot_fractions = self.config.get(
            'ocr_layout_slot_fractions',
            (
                (0.0, 0.5, 0.20, 0.52),   # 上行左
                (0.5, 1.0, 0.20, 0.52),   # 上行右
                # 下行从 0.32 起；底边用 0.88 与整页证件区更贴合（0.92 过高时子条带切分易错位）
                (0.0, 0.5, 0.32, 0.88),   # 下行左
                (0.5, 1.0, 0.32, 0.88),   # 下行右
            ),
        )
        # True：每一页均做全页 OCR（不依赖 pdfplumber/纯文本层）
        self.full_page_ocr_every_page = self.config.get('full_page_ocr_every_page', False)
        # add_redact_annot 填充色，0~1 RGB；默认黑块（物理擦除后底色）
        self.redact_fill = tuple(self.config.get('redact_fill', (0.0, 0.0, 0.0)))
        # OCR 字框常偏窄：擦除框在 PDF 坐标下至少此宽度（pt），并再经 _expand_id_redact_rect 扩边
        self.redact_id_min_width_pt = float(self.config.get('redact_id_min_width_pt', 220.0))
        self.options['ocr_text_length_threshold'] = self.ocr_text_length_threshold
        self.options['ocr_supplement_long_pages'] = self.ocr_supplement_long_pages

        # 页面图像缓存（确保每页只渲染一次）
        self._page_cache: Optional[PageImageCache] = None

        # 快速OCR配置：仅在需要时启用局部OCR
        self.use_fast_ocr = self.config.get('use_fast_ocr', True)
        self.ocr_only_on_text_fail = self.config.get('ocr_only_on_text_fail', True)

        # 异步保存相关
        self._save_lock = threading.Lock()

    def _check_dependencies(self):
        """检查必要的依赖库"""
        if not PYMUPDF_AVAILABLE:
            self.logger.warning("PyMuPDF (fitz) 未安装，PDF处理功能将受限")
            self.logger.info("请运行: pip install PyMuPDF")

        if not PDFPLUMBER_AVAILABLE:
            self.logger.warning("pdfplumber 未安装，精确文本提取功能将受限")
            self.logger.info("请运行: pip install pdfplumber")

        if not OCR_AVAILABLE:
            self.logger.warning("OCR依赖库未完全安装，扫描件识别功能将受限")
            self.logger.info("请运行: pip install pytesseract opencv-python numpy")

        if OCR_AVAILABLE and self.enable_ocr:
            self.logger.info("OCR功能已启用，将对扫描件进行识别")

    @staticmethod
    def _id_log_label(id_num: str) -> str:
        """日志中展示的身份证号（仅保留前后若干位）。"""
        if not id_num or len(id_num) < 8:
            return "****"
        return f"{id_num[:4]}****{id_num[-4:]}"

    def _page_needs_keyword_ocr(self, text: str) -> bool:
        """页内文本含证件类关键词时，对该页做整页 OCR（嵌入扫描件常见于此类页）。"""
        if not text:
            return False
        return any(k in text for k in self.ocr_force_keywords)

    def validate_no_plaintext_ids(self, pdf_path: str) -> Dict[str, Any]:
        """
        脱敏后对输出 PDF 做文本层复查：是否仍存在 18 位身份证模式。
        不替代人工对扫描件的抽查。
        """
        if not PYMUPDF_AVAILABLE:
            return {
                'ok': False,
                'remaining_count': -1,
                'remaining': [],
                'message': 'PyMuPDF 不可用，跳过校验',
            }
        remaining: List[Dict[str, Any]] = []
        try:
            with fitz.open(pdf_path) as doc:
                for page_num in range(len(doc)):
                    text = doc[page_num].get_text()
                    for fid in self.id_detector.detect_ids(text):
                        remaining.append({'page': page_num + 1, 'sample': self._id_log_label(fid)})
        except Exception as e:
            return {
                'ok': False,
                'remaining_count': -1,
                'remaining': [],
                'message': f'校验读文件失败: {e}',
            }
        return {
            'ok': len(remaining) == 0,
            'remaining_count': len(remaining),
            'remaining': remaining[:50],
            'message': '文本层未检出身份证模式' if not remaining else f'文本层仍检出 {len(remaining)} 处',
        }

    def detect_ids_in_pdf(self, pdf_path: str) -> Dict[str, Any]:
        """
        检测PDF文件中的身份证号码

        Args:
            pdf_path: PDF文件路径

        Returns:
            包含检测结果的字典
        """
        # 验证PDF文件
        is_valid, message = FileUtils.validate_pdf_file(pdf_path)
        if not is_valid:
            return {
                'success': False,
                'error': f"PDF文件无效: {message}",
                'file_path': pdf_path,
                'detected_ids': [],
                'page_results': []
            }

        try:
            self.logger.info(f"开始检测PDF文件: {pdf_path}")

            # 使用PyMuPDF提取文本
            if PYMUPDF_AVAILABLE:
                return self._detect_with_pymupdf(pdf_path)
            else:
                # 如果没有PyMuPDF，尝试使用pdfplumber
                if PDFPLUMBER_AVAILABLE:
                    return self._detect_with_pdfplumber(pdf_path)
                else:
                    return {
                        'success': False,
                        'error': "没有可用的PDF处理库。请安装PyMuPDF或pdfplumber。",
                        'file_path': pdf_path,
                        'detected_ids': [],
                        'page_results': []
                    }

        except Exception as e:
            error_msg = f"处理PDF文件时出错: {str(e)}"
            self.logger.error(error_msg, exc_info=True)
            return {
                'success': False,
                'error': error_msg,
                'file_path': pdf_path,
                'detected_ids': [],
                'page_results': []
            }

    def _detect_with_pymupdf(self, pdf_path: str) -> Dict[str, Any]:
        """
        使用PyMuPDF检测PDF中的身份证号码（优化版：使用缓存+局部OCR）

        Args:
            pdf_path: PDF文件路径

        Returns:
            检测结果
        """
        detected_ids = []
        page_results = []
        ocr_pages = 0

        with fitz.open(pdf_path) as doc:
            total_pages = len(doc)
            self.logger.info(f"PDF总页数: {total_pages}")

            # 初始化页面缓存
            self._page_cache = PageImageCache(self.ocr_render_scale)

            for page_num in range(total_pages):
                page = doc[page_num]

                # 提取页面文本
                text = page.get_text()

                # 文本层：严格模式 + 宽松 \d{17}[\dXx]（校验位过滤）
                ids_set_text = set(self.id_detector.detect_ids(text)) | set(
                    self.id_detector.find_ids_loose_18(text)
                )

                # 先检测嵌入图片中的身份证（使用缓存）
                ids_embed_list: List[str] = []
                embed_positions: List[Dict] = []
                if self.enable_ocr and OCR_AVAILABLE:
                    ids_embed_list, embed_positions = self._ids_from_embedded_images_with_positions(page, page_num)
                ids_embed: Set[str] = set(ids_embed_list)

                ids_ocr_only = list(ids_embed - ids_set_text)
                ids_on_page = list(ids_set_text | ids_embed)

                if ids_embed_list:
                    ocr_pages += 1
                    self.logger.info(
                        f"  第 {page_num + 1} 页 (局部OCR): 检测到 "
                        f"{len(ids_embed_list)} 个身份证号码"
                    )

                if ids_on_page:
                    detected_ids.extend(ids_on_page)

                    # 汇总所有位置信息：文本层 + 嵌入图片 + OCR
                    ids_with_pos = self.id_detector.detect_ids_with_positions(text)

                    # 嵌入图片位置：转换为与文本层相同的格式 (id_num, (start_pos, end_pos))
                    # 注意：嵌入图片位置是PDF坐标的Rect，需要转换为文本偏移量
                    # 由于文本偏移量无法从图片获取，我们存储为 (id_num, rect) 格式让脱敏阶段处理
                    if embed_positions:
                        for pos_info in embed_positions:
                            ids_with_pos.append((pos_info['id'], pos_info['rect']))

                    page_results.append({
                        'page_number': page_num + 1,
                        'text': text[:500] + "..." if len(text) > 500 else text,
                        'detected_ids': ids_on_page,
                        'ids_from_text': list(ids_set_text),
                        'ids_ocr_only': ids_ocr_only,
                        'id_positions': ids_with_pos,
                        'id_count': len(ids_on_page),
                        'ocr_used': len(ids_embed) > 0,
                        'embed_positions': embed_positions,
                    })

                    self.logger.info(f"  第 {page_num + 1} 页: 检测到 {len(ids_on_page)} 个身份证号码")
                else:
                    page_results.append({
                        'page_number': page_num + 1,
                        'text': text[:500] + "..." if len(text) > 500 else text,
                        'detected_ids': [],
                        'ids_from_text': [],
                        'ids_ocr_only': [],
                        'id_positions': [],
                        'id_count': 0,
                        'ocr_used': len(ids_embed) > 0,
                    })

            # 清空缓存
            self._page_cache.clear()

        # 去重
        unique_ids = list(set(detected_ids))

        msg = f"检测完成。共发现 {len(detected_ids)} 个身份证号码 ({len(unique_ids)} 个唯一)"
        if ocr_pages > 0:
            msg += f"，其中{ocr_pages}页使用了OCR识别"

        return {
            'success': True,
            'file_path': pdf_path,
            'total_pages': total_pages,
            'total_ids': len(detected_ids),
            'unique_ids': len(unique_ids),
            'detected_ids': detected_ids,
            'unique_detected_ids': unique_ids,
            'page_results': page_results,
            'message': msg,
            'ocr_pages_used': ocr_pages
        }

    def _detect_ids_with_ocr_fast(self, page, page_num: int) -> Dict[str, Any]:
        """
        快速OCR检测：仅对嵌入图片进行OCR，不进行整页渲染OCR。
        使用页面缓存和快速Tesseract配置。
        """
        if not OCR_AVAILABLE or not self.enable_ocr:
            return {'ids_found': [], 'id_positions': [], 'text': ''}

        try:
            # 检查页面缓存
            if self._page_cache is None:
                self._page_cache = PageImageCache(self.ocr_render_scale)

            # 获取嵌入图片的身份证
            ids_from_images, positions = self._ids_from_embedded_images_with_positions(page, page_num)

            return {
                'ids_found': ids_from_images,
                'id_positions': positions,
                'text': '',
            }
        except Exception as e:
            self.logger.debug(f"快速OCR检测失败: {str(e)}")
            return {'ids_found': [], 'id_positions': [], 'text': ''}

    def _ids_from_embedded_images_fast(self, page, page_num: int) -> List[str]:
        """
        快速检测嵌入图片中的身份证（使用缓存和快速OCR配置）。
        """
        if not OCR_AVAILABLE or not self.enable_ocr:
            return []

        ids_found: List[str] = []
        seen = set()

        try:
            for bbox_pdf, bgr in self._iter_embedded_images_bgr(page):
                ih, iw = bgr.shape[:2]

                # 使用快速OCR配置
                if self.use_fast_ocr:
                    ids = self._fast_ocr_detect_ids(bgr)
                else:
                    ids, _ = self._collect_ids_from_cv2_bgr(bgr)

                for x in ids:
                    if x not in seen:
                        seen.add(x)
                        ids_found.append(x)
        except Exception as e:
            self.logger.debug(f"嵌入图片OCR检测失败: {str(e)}")

        return ids_found

    def _detect_and_position_from_data(
        self, data: Dict, image_shape: Tuple[int, ...]
    ) -> Tuple[List[str], Dict[str, List[Dict]], str]:
        """
        从单次 image_to_data 结果中同时完成 ID 检测和位置提取。
        返回 (ids_found, positions_by_id, text)。
        """
        n_boxes = len(data['text'])
        oh, ow = image_shape[:2]

        text = '\n'.join(data['text'][i] for i in range(n_boxes) if data['text'][i].strip())

        ids_norm = self.id_detector.detect_ids(text)
        ids_norm = [x for x in ids_norm if self.id_detector._validate_check_digit(x)]
        ids_noise = self.id_detector.detect_ids_from_ocr_noise(text)
        ids_loose = self.id_detector.find_ids_loose_18(text)

        ids_seen: set = set()
        ids_found: List[str] = []
        for x in ids_norm + ids_noise + ids_loose:
            if x not in ids_seen:
                ids_seen.add(x)
                ids_found.append(x)

        positions_by_id: Dict[str, List[Dict]] = {}
        for id_num in ids_found:
            positions = self._extract_positions_from_data(data, id_num, oh, ow)
            if positions:
                positions_by_id[id_num] = self._dedupe_image_positions(positions)

        return ids_found, positions_by_id, text

    def _extract_positions_from_data(
        self, data: Dict, id_number: str, oh: int, ow: int
    ) -> List[Dict]:
        """从 image_to_data 结果提取指定 ID 的像素位置（无需额外 Tesseract 调用）。"""
        positions: List[Dict] = []
        n_boxes = len(data['text'])
        id_chars = list(id_number)
        conf_min = 28

        def _conf(idx: int) -> int:
            try:
                v = int(float(data['conf'][idx]))
                return v if v >= 0 else 0
            except (ValueError, TypeError, IndexError):
                return 0

        for bi in range(n_boxes):
            tw = data['text'][bi].strip()
            if not tw or _conf(bi) < 18:
                continue
            if id_number in tw:
                left = int(data['left'][bi])
                top = int(data['top'][bi])
                bw = int(data['width'][bi])
                bh = int(data['height'][bi])
                if len(tw) > len(id_number):
                    pos = tw.find(id_number)
                    if pos >= 0:
                        frac_s = pos / len(tw)
                        frac_w = len(id_number) / len(tw)
                        left = left + int(bw * frac_s)
                        bw = max(int(bw * frac_w), 1)
                pad = 12
                positions.append({
                    'x': max(0, left - pad),
                    'y': max(0, top - pad),
                    'width': min(ow, bw + 2 * pad),
                    'height': min(oh, bh + 2 * pad),
                    'text': id_number,
                })

        i = 0
        while i < n_boxes:
            if _conf(i) < conf_min and not (data['text'][i].strip().isdigit()):
                i += 1
                continue
            match_idx: List[int] = []
            match_len = 0
            j = i
            while j < n_boxes and match_len < len(id_chars):
                t = data['text'][j].strip()
                if t == '':
                    j += 1
                    continue
                if _conf(j) < conf_min and not t.isdigit():
                    j += 1
                    continue
                if t == id_chars[match_len]:
                    match_idx.append(j)
                    match_len += 1
                    j += 1
                else:
                    break
            if match_len >= 15:
                left = min(data['left'][k] for k in match_idx)
                top = min(data['top'][k] for k in match_idx)
                right = max(data['left'][k] + data['width'][k] for k in match_idx)
                bottom = max(data['top'][k] + data['height'][k] for k in match_idx)
                pad = 12
                positions.append({
                    'x': max(0, left - pad),
                    'y': max(0, top - pad),
                    'width': min(ow, right - left + 2 * pad),
                    'height': min(oh, bottom - top + 2 * pad),
                    'text': ''.join(id_chars[:match_len]),
                })
            i += 1

        if not positions:
            line_idxs: Dict[Tuple[int, int, int], List[int]] = defaultdict(list)
            for idx in range(n_boxes):
                key = (int(data['block_num'][idx]), int(data['par_num'][idx]), int(data['line_num'][idx]))
                line_idxs[key].append(idx)
            for _lk, idxs in line_idxs.items():
                idxs = sorted(idxs, key=lambda x: int(data['left'][x]))
                parts = [data['text'][idx].strip() for idx in idxs if data['text'][idx].strip()]
                line_text = ''.join(parts)
                compact = re.sub(r'\s+', '', line_text)
                hit = id_number in line_text or id_number in compact
                if not hit:
                    loose = self.id_detector.find_ids_loose_18(line_text + ' ' + compact)
                    hit = id_number in loose
                if not hit:
                    continue
                single_box_hit = None
                for bi in idxs:
                    tw = data['text'][bi].strip()
                    if not tw:
                        continue
                    tw_clean = re.sub(r'\s+', '', tw)
                    if id_number in tw or id_number in tw_clean:
                        single_box_hit = bi
                        break
                if single_box_hit is not None:
                    bi = single_box_hit
                    tw = data['text'][bi].strip()
                    tw_clean = re.sub(r'\s+', '', tw)
                    left = int(data['left'][bi])
                    top = int(data['top'][bi])
                    bw = int(data['width'][bi])
                    bh = int(data['height'][bi])
                    if id_number in tw:
                        pos = tw.find(id_number)
                        frac_s = pos / len(tw) if len(tw) > 0 else 0
                        frac_w = len(id_number) / len(tw) if len(tw) > 0 else 1
                    elif id_number in tw_clean:
                        pos = tw_clean.find(id_number)
                        frac_s = pos / len(tw_clean) if len(tw_clean) > 0 else 0
                        frac_w = len(id_number) / len(tw_clean) if len(tw_clean) > 0 else 1
                    else:
                        frac_s, frac_w = 0, 1
                    adj_left = left + int(bw * frac_s)
                    adj_bw = max(int(bw * frac_w), 1)
                    pad = 12
                    positions.append({
                        'x': max(0, adj_left - pad),
                        'y': max(0, top - pad),
                        'width': min(ow, adj_bw + 2 * pad),
                        'height': min(oh, bh + 2 * pad),
                        'text': id_number,
                    })
                else:
                    use = [idx for idx in idxs if data['text'][idx].strip()]
                    if not use:
                        continue
                    left = min(int(data['left'][idx]) for idx in use)
                    top = min(int(data['top'][idx]) for idx in use)
                    right = max(int(data['left'][idx]) + int(data['width'][idx]) for idx in use)
                    bottom = max(int(data['top'][idx]) + int(data['height'][idx]) for idx in use)
                    pad = 14
                    positions.append({
                        'x': max(0, left - pad),
                        'y': max(0, top - pad),
                        'width': min(ow, right - left + 2 * pad),
                        'height': min(oh, bottom - top + 2 * pad),
                        'text': id_number,
                    })

        return positions

    def _ocr_single_image(self, bgr) -> Tuple[List[str], Dict[str, List[Dict]]]:
        """对单张 BGR 图像做一次 image_to_data，返回 (ids, positions_by_id)。
        大图自动缩小后 OCR，坐标映射回原尺寸。
        """
        ih, iw = bgr.shape[:2]
        if ih < 80 or iw < 150:
            return [], {}

        scale = 1.0
        max_dim = 4000
        work = bgr
        if max(ih, iw) > max_dim:
            scale = max_dim / max(ih, iw)
            work = cv2.resize(
                bgr,
                (max(1, int(iw * scale)), max(1, int(ih * scale))),
                interpolation=cv2.INTER_AREA,
            )

        gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        thresh = cv2.adaptiveThreshold(
            gray, 255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            11, 2
        )

        data = pytesseract.image_to_data(
            thresh, lang='chi_sim+eng',
            config=r'--oem 3 --psm 6',
            output_type=pytesseract.Output.DICT,
        )
        ids_from_ocr, pos_by_id, text = self._detect_and_position_from_data(data, work.shape)

        if not ids_from_ocr:
            data = pytesseract.image_to_data(
                gray, lang='chi_sim+eng',
                config=r'--oem 3 --psm 6',
                output_type=pytesseract.Output.DICT,
            )
            ids_from_ocr, pos_by_id, _ = self._detect_and_position_from_data(data, work.shape)

        if scale < 1.0:
            inv = 1.0 / scale
            for id_num in pos_by_id:
                for pos in pos_by_id[id_num]:
                    pos['x'] = pos['x'] * inv
                    pos['y'] = pos['y'] * inv
                    pos['width'] = pos['width'] * inv
                    pos['height'] = pos['height'] * inv

        if ids_from_ocr and max(ih, iw) > max_dim:
            tile_extra = self._ocr_fullres_positions(bgr, ids_from_ocr)
            for id_num, positions in tile_extra.items():
                pos_by_id.setdefault(id_num, []).extend(positions)

        for id_num in pos_by_id:
            pos_by_id[id_num] = self._dedupe_image_positions(pos_by_id[id_num])

        return ids_from_ocr, pos_by_id

    def _ocr_fullres_positions(
        self, bgr, known_ids: List[str]
    ) -> Dict[str, List[Dict]]:
        """在原始分辨率灰度图上做一次 OCR，为已知 ID 查找全部位置（含模糊匹配）。"""
        ih, iw = bgr.shape[:2]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        extra: Dict[str, List[Dict]] = {}

        data = pytesseract.image_to_data(
            gray, lang='chi_sim+eng',
            config=r'--oem 3 --psm 6',
            output_type=pytesseract.Output.DICT,
        )

        for id_num in known_ids:
            positions = self._extract_positions_from_data(data, id_num, ih, iw)
            if not positions:
                positions = self._fuzzy_extract_positions(data, id_num, ih, iw)
            if positions:
                extra[id_num] = positions

        return extra

    def _fuzzy_extract_positions(
        self, data: Dict, id_number: str, oh: int, ow: int, min_match: int = 16
    ) -> List[Dict]:
        """模糊匹配：在 OCR 文本中查找与已知 ID 相近的字符串（容忍 ≤2 字符误差）。"""
        positions: List[Dict] = []
        n_boxes = len(data['text'])
        id_len = len(id_number)

        for bi in range(n_boxes):
            tw = data['text'][bi].strip()
            if not tw or len(tw) < id_len - 2:
                continue

            best_matches = 0
            best_start = 0
            for start in range(len(tw) - id_len + 3):
                substr = tw[start:start + id_len]
                if len(substr) < id_len - 2:
                    break
                matched = sum(1 for a, b in zip(substr, id_number) if a == b)
                if matched > best_matches:
                    best_matches = matched
                    best_start = start

            if best_matches < min_match:
                continue

            left = int(data['left'][bi])
            top = int(data['top'][bi])
            bw = int(data['width'][bi])
            bh = int(data['height'][bi])
            if len(tw) > id_len:
                frac_s = best_start / len(tw) if len(tw) > 0 else 0
                frac_w = id_len / len(tw) if len(tw) > 0 else 1
                left = left + int(bw * frac_s)
                bw = max(int(bw * frac_w), 1)
            pad = 14
            positions.append({
                'x': max(0, left - pad),
                'y': max(0, top - pad),
                'width': min(ow, bw + 2 * pad),
                'height': min(oh, bh + 2 * pad),
                'text': id_number,
            })

        return positions

    # ------------------------------------------------------------------
    # 跨行拼接 & 片段匹配 & 跨页搜索 — 处理社保编号表格等分行显示场景
    # ------------------------------------------------------------------

    def _extract_cross_line_positions(
        self, data: Dict, id_number: str, oh: int, ow: int
    ) -> List[Dict]:
        """在同一段落的不同行中拼接文本，查找被表格单元格分行拆开的 ID。"""
        positions: List[Dict] = []
        n_boxes = len(data['text'])

        par_groups: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        for idx in range(n_boxes):
            key = (int(data['block_num'][idx]), int(data['par_num'][idx]))
            par_groups[key].append(idx)

        for _pk, idxs in par_groups.items():
            idxs = sorted(idxs, key=lambda x: (int(data['top'][x]), int(data['left'][x])))
            parts = [data['text'][idx].strip() for idx in idxs if data['text'][idx].strip()]
            combined = re.sub(r'[\s|:：]+', '', ''.join(parts))

            if id_number not in combined:
                loose = self.id_detector.find_ids_loose_18(combined)
                if id_number not in loose:
                    continue

            relevant = [idx for idx in idxs if data['text'][idx].strip()]
            if not relevant:
                continue
            left = min(int(data['left'][idx]) for idx in relevant)
            top = min(int(data['top'][idx]) for idx in relevant)
            right = max(int(data['left'][idx]) + int(data['width'][idx]) for idx in relevant)
            bottom = max(int(data['top'][idx]) + int(data['height'][idx]) for idx in relevant)
            pad = 14
            positions.append({
                'x': max(0, left - pad),
                'y': max(0, top - pad),
                'width': min(ow, right - left + 2 * pad),
                'height': min(oh, bottom - top + 2 * pad),
                'text': id_number,
            })

        return positions

    def _find_id_fragment_positions(
        self, data: Dict, id_number: str, oh: int, ow: int,
        min_frag: int = 6, max_gap: int = 250
    ) -> List[Dict]:
        """在 OCR 数据中查找已知 ID 的连续片段（≥6 位匹配），
        将上下相邻的命中框合并为覆盖整个分行号码的矩形。
        适用于表格单元格分行显示 + OCR 有少量误差的场景。
        """
        id_clean = re.sub(r'[^0-9Xx]', '', id_number).upper()
        if len(id_clean) < min_frag:
            return []

        windows: set = set()
        for s in range(len(id_clean) - min_frag + 1):
            windows.add(id_clean[s:s + min_frag])

        n_boxes = len(data['text'])
        hits: List[Dict] = []
        for bi in range(n_boxes):
            tw = data['text'][bi].strip()
            digits = re.sub(r'[^0-9Xx]', '', tw).upper()
            if len(digits) < min_frag:
                continue
            for w in windows:
                if w in digits:
                    hits.append({
                        'left': int(data['left'][bi]),
                        'top': int(data['top'][bi]),
                        'width': int(data['width'][bi]),
                        'height': int(data['height'][bi]),
                    })
                    break

        if not hits:
            return []

        hits.sort(key=lambda h: h['top'])
        groups: List[List[Dict]] = []
        cur = [hits[0]]
        for h in hits[1:]:
            prev_bottom = cur[-1]['top'] + cur[-1]['height']
            if h['top'] - prev_bottom < max_gap:
                cur.append(h)
            else:
                groups.append(cur)
                cur = [h]
        groups.append(cur)

        positions: List[Dict] = []
        for group in groups:
            left = min(h['left'] for h in group)
            top = min(h['top'] for h in group)
            right = max(h['left'] + h['width'] for h in group)
            bottom = max(h['top'] + h['height'] for h in group)
            line_h = max(h['height'] for h in group)
            bottom = bottom + line_h + 30
            pad = 14
            positions.append({
                'x': max(0, left - pad),
                'y': max(0, top - pad),
                'width': min(ow, right - left + 2 * pad),
                'height': min(oh, bottom - top + 2 * pad),
                'text': id_number,
            })

        return positions

    def _enrich_cross_page_ids(
        self, detection_result: Dict, pdf_path: str
    ) -> None:
        """检测完成后，在未检出页面搜索已知 ID（覆盖社保编号表格等场景）。
        仅对含大嵌入图但未检出 ID 的页面执行，不影响已有检测结果。
        """
        all_ids = detection_result.get('unique_detected_ids', [])
        if not all_ids or not PYMUPDF_AVAILABLE:
            return

        page_results = detection_result.get('page_results', [])
        doc = fitz.open(pdf_path)
        enriched = 0

        try:
            for page_idx in range(doc.page_count):
                if page_idx >= len(page_results):
                    break
                pr = page_results[page_idx]
                if pr.get('detected_ids'):
                    continue

                page = doc[page_idx]
                found_ids: List[str] = []
                found_positions: List[Dict] = []

                # 文本层搜索：直接在 PDF 文本层查找已知 ID
                for id_num in all_ids:
                    try:
                        for r in page.search_for(id_num):
                            if id_num not in found_ids:
                                found_ids.append(id_num)
                            found_positions.append({'id': id_num, 'rect': r})
                    except Exception:
                        continue

                # 嵌入图搜索：OCR + 多策略匹配
                for bbox_pdf, bgr in self._iter_embedded_images_bgr(page):
                    ih, iw = bgr.shape[:2]
                    if max(ih, iw) < 800:
                        continue

                    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                    data = pytesseract.image_to_data(
                        gray, lang='chi_sim+eng',
                        config=r'--oem 3 --psm 6',
                        output_type=pytesseract.Output.DICT,
                    )

                    for id_num in all_ids:
                        positions = self._extract_positions_from_data(data, id_num, ih, iw)
                        if not positions:
                            positions = self._extract_cross_line_positions(data, id_num, ih, iw)
                        if not positions:
                            positions = self._fuzzy_extract_positions(data, id_num, ih, iw)
                        if not positions:
                            positions = self._find_id_fragment_positions(data, id_num, ih, iw)
                        if not positions:
                            continue
                        if id_num not in found_ids:
                            found_ids.append(id_num)
                        for pos in positions:
                            pdf_rect = self._map_img_pos_to_pdf_rect(bbox_pdf, pos, iw, ih)
                            found_positions.append({'id': id_num, 'rect': pdf_rect})

                if found_ids:
                    pr['detected_ids'] = found_ids
                    pr['embed_positions'] = found_positions
                    pr['id_positions'] = found_positions
                    enriched += 1
                    self.logger.info(
                        f"  第 {page_idx + 1} 页 (跨页搜索): 发现 {len(found_positions)} 处已知 ID"
                    )
        finally:
            doc.close()

        if enriched:
            self.logger.info(f"跨页搜索完成: 在 {enriched} 个额外页面发现已知 ID")

    def _ids_from_embedded_images_with_positions(self, page, page_num: int) -> Tuple[List[str], List[Dict]]:
        """
        检测嵌入图片中的身份证并返回位置信息。
        每张唯一嵌入图仅调用一次 image_to_data（同一 xref 多 rect 共享结果）。
        """
        if not OCR_AVAILABLE or not self.enable_ocr:
            return [], []

        ids_found: List[str] = []
        positions: List[Dict] = []
        seen_ids: set = set()
        ocr_cache: Dict[int, Tuple[List[str], Dict[str, List[Dict]]]] = {}

        try:
            for bbox_pdf, bgr in self._iter_embedded_images_bgr(page):
                ih, iw = bgr.shape[:2]

                img_key = id(bgr)
                if img_key not in ocr_cache:
                    ocr_cache[img_key] = self._ocr_single_image(bgr)

                ids_from_ocr, pos_by_id = ocr_cache[img_key]
                if not ids_from_ocr:
                    continue

                for id_num in ids_from_ocr:
                    if id_num not in seen_ids:
                        seen_ids.add(id_num)
                        ids_found.append(id_num)

                    for pos in pos_by_id.get(id_num, []):
                        pdf_rect = self._map_img_pos_to_pdf_rect(bbox_pdf, pos, iw, ih)
                        positions.append({
                            'id': id_num,
                            'rect': pdf_rect,
                            'page': page_num,
                        })

        except Exception as e:
            self.logger.debug(f"嵌入图片位置检测失败: {str(e)}")

        return ids_found, positions

    def _fast_ocr_detect_ids(self, image) -> List[str]:
        """
        使用快速OCR配置检测身份证号码。
        仅使用数字+X白名单和PSM 6配置。
        """
        if image is None or not OCR_AVAILABLE:
            return []

        try:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            thresh = cv2.adaptiveThreshold(
                gray, 255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                11, 2
            )

            # 使用快速配置
            text = pytesseract.image_to_string(
                thresh,
                lang='chi_sim+eng',
                config=r'--oem 3 --psm 6'
            )

            # 检测身份证
            ids = self.id_detector.detect_ids(text)
            ids_loose = self.id_detector.find_ids_loose_18(text)

            # 合并结果
            seen = set()
            result = []
            for x in ids + ids_loose:
                if x not in seen:
                    seen.add(x)
                    result.append(x)

            return result
        except Exception as e:
            self.logger.debug(f"快速OCR检测失败: {str(e)}")
            return []

    def _light_ocr_string_from_bgr(self, image) -> str:
        """对局部图做轻量 OCR（单通道），用于证件图下方号码补强。"""
        if image is None or not OCR_AVAILABLE or image.size == 0:
            return ''
        try:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            th = cv2.adaptiveThreshold(
                gray, 255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                11, 2
            )
            return pytesseract.image_to_string(
                th, lang='chi_sim+eng', config=r'--oem 3 --psm 6'
            )
        except Exception:
            return ''

    def _collect_ids_from_cv2_bgr(self, image) -> Tuple[List[str], str]:
        """
        对嵌入图 BGR 图像做 OCR：单次 chi_sim+eng PSM 6（+ 可选灰度回退）。
        原来 6 次变体调用精简为 1-2 次。
        """
        if image is None or not OCR_AVAILABLE:
            return [], ''
        try:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            thresh = cv2.adaptiveThreshold(
                gray, 255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                11, 2
            )

            text = pytesseract.image_to_string(
                thresh, lang='chi_sim+eng', config=r'--oem 3 --psm 6'
            )

            ids_norm = self.id_detector.detect_ids(text)
            ids_norm = [
                x for x in ids_norm
                if self.id_detector._validate_check_digit(x)
            ]
            ids_noise = self.id_detector.detect_ids_from_ocr_noise(text)
            ids_loose = self.id_detector.find_ids_loose_18(text)

            if not ids_norm and not ids_loose and not ids_noise:
                text_gray = pytesseract.image_to_string(
                    gray, lang='chi_sim+eng', config=r'--oem 3 --psm 6'
                )
                text = text + "\n" + text_gray
                ids_norm = self.id_detector.detect_ids(text)
                ids_norm = [
                    x for x in ids_norm
                    if self.id_detector._validate_check_digit(x)
                ]
                ids_noise = self.id_detector.detect_ids_from_ocr_noise(text)
                ids_loose = self.id_detector.find_ids_loose_18(text)

            ids_boost: List[str] = []
            if '公民身份号码' in text or '身份号码' in text:
                h0 = image.shape[0]
                sub = image[int(h0 * 0.40):, :]
                boost_text = self._light_ocr_string_from_bgr(sub)
                ids_boost = self.id_detector.find_ids_loose_18(boost_text)
                ids_boost.extend(self.id_detector.detect_ids_from_ocr_noise(boost_text))

            ids_seen: set = set()
            ids_found: List[str] = []
            for x in ids_norm + ids_noise + ids_loose + ids_boost:
                if x not in ids_seen:
                    ids_seen.add(x)
                    ids_found.append(x)
            return ids_found, text
        except Exception as e:
            self.logger.debug(f"_collect_ids_from_cv2_bgr: {str(e)}")
            return [], ''

    def _detect_ids_with_ocr(self, page) -> Dict[str, Any]:
        """
        使用OCR检测页面中的身份证号码（多 PSM + 二值/灰度双通道，并做数字串滑动恢复）。
        """
        if not OCR_AVAILABLE:
            return {'ids_found': [], 'id_positions': [], 'text': ''}

        try:
            s = self.ocr_render_scale
            mat = fitz.Matrix(s, s)
            pix = page.get_pixmap(matrix=mat)
            img_data = pix.tobytes("png")

            nparr = np.frombuffer(img_data, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if image is None:
                return {'ids_found': [], 'id_positions': [], 'text': ''}

            ids_found, merged = self._collect_ids_from_cv2_bgr(image)

            id_positions = []
            for id_num in ids_found:
                positions = self._get_id_positions_in_image(image, id_num)
                if positions:
                    id_positions.extend(positions)

            return {
                'ids_found': ids_found,
                'id_positions': id_positions,
                'text': merged[:8000],
            }

        except Exception as e:
            self.logger.debug(f"OCR处理失败: {str(e)}")
            return {'ids_found': [], 'id_positions': [], 'text': ''}

    @staticmethod
    def _dedupe_image_positions(positions: List[Dict]) -> List[Dict]:
        """合并同一号码多处命中：IoU 高则视为同一框，保留并集外接矩形。"""
        if not positions:
            return []

        def _box(p):
            return p['x'], p['y'], p['x'] + p['width'], p['y'] + p['height']

        def _iou(a, b) -> float:
            ax0, ay0, ax1, ay1 = _box(a)
            bx0, by0, bx1, by1 = _box(b)
            ix0, iy0 = max(ax0, bx0), max(ay0, by0)
            ix1, iy1 = min(ax1, bx1), min(ay1, by1)
            iw, ih = max(0, ix1 - ix0), max(0, iy1 - iy0)
            inter = iw * ih
            if inter <= 0:
                return 0.0
            ua = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
            return inter / ua if ua > 0 else 0.0

        merged: List[Dict] = []
        for p in positions:
            replaced = False
            for i, m in enumerate(merged):
                if _iou(p, m) > 0.45:
                    x0 = min(p['x'], m['x'])
                    y0 = min(p['y'], m['y'])
                    x1 = max(p['x'] + p['width'], m['x'] + m['width'])
                    y1 = max(p['y'] + p['height'], m['y'] + m['height'])
                    merged[i] = {
                        'x': x0,
                        'y': y0,
                        'width': x1 - x0,
                        'height': y1 - y0,
                        'text': m.get('text', ''),
                    }
                    replaced = True
                    break
            if not replaced:
                merged.append(dict(p))
        return merged

    def _get_id_positions_in_image_single_psm(
        self, image, id_number: str, custom_config: str
    ) -> List[Dict]:
        """单次 image_to_data（指定 PSM）。"""
        if not OCR_AVAILABLE:
            return []
        try:
            data = pytesseract.image_to_data(
                image, lang='chi_sim+eng',
                config=custom_config,
                output_type=pytesseract.Output.DICT,
            )
            positions: List[Dict] = []
            n_boxes = len(data['text'])
            id_chars = list(id_number)
            conf_min = 28

            def _conf(idx: int) -> int:
                try:
                    v = int(float(data['conf'][idx]))
                    return v if v >= 0 else 0
                except (ValueError, TypeError, IndexError):
                    return 0

            oh, ow = image.shape[:2]
            for bi in range(n_boxes):
                tw = data['text'][bi].strip()
                if not tw or _conf(bi) < 18:
                    continue
                if id_number in tw:
                    left = int(data['left'][bi])
                    top = int(data['top'][bi])
                    bw = int(data['width'][bi])
                    bh = int(data['height'][bi])
                    if len(tw) > len(id_number):
                        pos = tw.find(id_number)
                        if pos >= 0:
                            frac_s = pos / len(tw)
                            frac_w = len(id_number) / len(tw)
                            left = left + int(bw * frac_s)
                            bw = max(int(bw * frac_w), 1)
                    pad = 12
                    positions.append({
                        'x': max(0, left - pad),
                        'y': max(0, top - pad),
                        'width': min(ow, bw + 2 * pad),
                        'height': min(oh, bh + 2 * pad),
                        'text': id_number,
                    })

            i = 0
            while i < n_boxes:
                if _conf(i) < conf_min and not (data['text'][i].strip().isdigit()):
                    i += 1
                    continue

                match_idx: List[int] = []
                match_len = 0
                j = i
                while j < n_boxes and match_len < len(id_chars):
                    t = data['text'][j].strip()
                    if t == '':
                        j += 1
                        continue
                    if _conf(j) < conf_min and not t.isdigit():
                        j += 1
                        continue
                    if t == id_chars[match_len]:
                        match_idx.append(j)
                        match_len += 1
                        j += 1
                    else:
                        break

                if match_len >= 15:
                    left = min(data['left'][k] for k in match_idx)
                    top = min(data['top'][k] for k in match_idx)
                    right = max(data['left'][k] + data['width'][k] for k in match_idx)
                    bottom = max(data['top'][k] + data['height'][k] for k in match_idx)
                    pad = 12
                    positions.append({
                        'x': max(0, left - pad),
                        'y': max(0, top - pad),
                        'width': min(ow, right - left + 2 * pad),
                        'height': min(oh, bottom - top + 2 * pad),
                        'text': ''.join(id_chars[:match_len]),
                    })

                i += 1

            return positions
        except Exception as e:
            self.logger.debug(f"_get_id_positions_in_image_single_psm: {e}")
            return []

    def _get_id_positions_from_line_groups(self, image, id_number: str) -> List[Dict]:
        """
        按 tesseract 行聚合词框再拼成一行文本。证件底纹下常拆成多词框，字级串联会漏第二处号码。
        优化：当ID仅出现在单个词框内时，使用精确的字符级坐标而非整行边界。
        """
        if not OCR_AVAILABLE:
            return []
        try:
            data = pytesseract.image_to_data(
                image, lang='chi_sim+eng',
                config=r'--oem 3 --psm 6',
                output_type=pytesseract.Output.DICT,
            )
            n = len(data['text'])
            oh, ow = image.shape[:2]
            line_idxs: Dict[Tuple[int, int, int], List[int]] = defaultdict(list)
            for i in range(n):
                key = (int(data['block_num'][i]), int(data['par_num'][i]), int(data['line_num'][i]))
                line_idxs[key].append(i)
            out: List[Dict] = []
            for _lk, idxs in line_idxs.items():
                idxs = sorted(idxs, key=lambda x: int(data['left'][x]))
                parts = [data['text'][i].strip() for i in idxs if data['text'][i].strip()]
                line_text = ''.join(parts)
                compact = re.sub(r'\s+', '', line_text)
                hit = id_number in line_text or id_number in compact
                if not hit:
                    loose = self.id_detector.find_ids_loose_18(line_text + ' ' + compact)
                    hit = id_number in loose
                if not hit:
                    continue

                # 检查ID是否在单个词框内（精确匹配）
                single_box_hit = None
                for bi in idxs:
                    tw = data['text'][bi].strip()
                    if not tw:
                        continue
                    tw_clean = re.sub(r'\s+', '', tw)
                    if id_number in tw or id_number in tw_clean:
                        # 找到了单个包含ID的词框，使用精确坐标
                        single_box_hit = bi
                        break

                if single_box_hit is not None:
                    # 使用单个词框的精确坐标（带字符级偏移计算）
                    bi = single_box_hit
                    tw = data['text'][bi].strip()
                    tw_clean = re.sub(r'\s+', '', tw)
                    left = int(data['left'][bi])
                    top = int(data['top'][bi])
                    bw = int(data['width'][bi])
                    bh = int(data['height'][bi])

                    # 计算ID在词框中的精确位置和宽度
                    if id_number in tw:
                        pos = tw.find(id_number)
                        frac_s = pos / len(tw) if len(tw) > 0 else 0
                        frac_w = len(id_number) / len(tw) if len(tw) > 0 else 1
                    elif id_number in tw_clean:
                        pos = tw_clean.find(id_number)
                        frac_s = pos / len(tw_clean) if len(tw_clean) > 0 else 0
                        frac_w = len(id_number) / len(tw_clean) if len(tw_clean) > 0 else 1
                    else:
                        frac_s, frac_w = 0, 1

                    adj_left = left + int(bw * frac_s)
                    adj_bw = max(int(bw * frac_w), 1)

                    pad = 12
                    out.append({
                        'x': max(0, adj_left - pad),
                        'y': max(0, top - pad),
                        'width': min(ow, adj_bw + 2 * pad),
                        'height': min(oh, bh + 2 * pad),
                        'text': id_number,
                    })
                else:
                    # ID分散在多个词框，使用整行边界（原有逻辑）
                    use = [i for i in idxs if data['text'][i].strip()]
                    if not use:
                        continue
                    left = min(int(data['left'][i]) for i in use)
                    top = min(int(data['top'][i]) for i in use)
                    right = max(int(data['left'][i]) + int(data['width'][i]) for i in use)
                    bottom = max(int(data['top'][i]) + int(data['height'][i]) for i in use)
                    pad = 14
                    out.append({
                        'x': max(0, left - pad),
                        'y': max(0, top - pad),
                        'width': min(ow, right - left + 2 * pad),
                        'height': min(oh, bottom - top + 2 * pad),
                        'text': id_number,
                    })
            return out
        except Exception as e:
            self.logger.debug(f"_get_id_positions_from_line_groups: {e}")
            return []

    def _get_id_positions_in_image(self, image, id_number: str) -> List[Dict]:
        """
        获取身份证号码在图像中的位置（单次 PSM 6，失败时降级 line groups）。
        """
        if not OCR_AVAILABLE:
            return []
        try:
            positions = self._get_id_positions_in_image_single_psm(
                image, id_number, r'--oem 3 --psm 6'
            )
            positions = self._dedupe_image_positions(positions)
            if positions:
                return positions
            positions = self._get_id_positions_from_line_groups(image, id_number)
            return self._dedupe_image_positions(positions)
        except Exception as e:
            self.logger.debug(f"获取位置失败: {str(e)}")
            return []

    def _append_positions_from_tiles_and_layout_slots(
        self, image: Any, id_number: str
    ) -> List[Dict]:
        """
        在单张整图（通常取 BGR 原图）上追加：证件附件页「上下行×左右」槽位裁剪；
        下行槽位再切下半幅，避免只命中表头重复号码、漏掉下方证件上的同一号码。
        仅对「第一路」图像调用一次，避免在灰度/二值多 variant 上重复跑_tesseract。
        """
        if not OCR_AVAILABLE:
            return []
        ih, iw = image.shape[:2]
        merged: List[Dict] = []
        if max(ih, iw) < self.ocr_tile_min_side_px:
            return merged

        # 仅用「上下行 + 左右」槽位，避免与几何四等分重复且更贴合「附：身份证」类标题区占位
        for xa0, xa1, ya0, ya1 in self.ocr_layout_slot_fractions:
            x0 = int(iw * float(xa0))
            x1 = int(iw * float(xa1))
            y0 = int(ih * float(ya0))
            y1 = int(ih * float(ya1))
            if x1 <= x0 or y1 <= y0:
                continue
            tile_orig = image[y0:y1, x0:x1]
            th0, tw0 = tile_orig.shape[:2]

            def _collect_from_tile(timg, off_x: float, off_y: float) -> None:
                sc = 1.0
                work = timg
                h_i, w_i = timg.shape[:2]
                if min(h_i, w_i) < 700:
                    sc = 700 / float(min(h_i, w_i))
                    work = cv2.resize(
                        timg,
                        (max(1, int(round(w_i * sc))), max(1, int(round(h_i * sc)))),
                        interpolation=cv2.INTER_CUBIC,
                    )
                for pos in self._get_id_positions_in_image(work, id_number):
                    merged.append({
                        'x': pos['x'] / sc + off_x,
                        'y': pos['y'] / sc + off_y,
                        'width': pos['width'] / sc,
                        'height': pos['height'] / sc,
                        'text': pos.get('text', id_number),
                    })

            _collect_from_tile(tile_orig, float(x0), float(y0))
            # 下行槽位内证件号码多在下半幅；整槽 OCR 常只命中表头同一号码
            if float(ya0) >= 0.30 and th0 > 80:
                yo_cut = int(round(th0 * 0.45))
                if th0 - yo_cut > 24:
                    _collect_from_tile(
                        tile_orig[yo_cut:, :],
                        float(x0),
                        float(y0 + yo_cut),
                    )
        return merged

    def _get_id_positions_psm7_line(self, image, id_number: str) -> List[Dict]:
        """单行 OCR 降级，用于字级框对不齐时粗略定位。"""
        if not OCR_AVAILABLE:
            return []
        try:
            h, w = image.shape[:2]
            custom_config = r'--oem 3 --psm 7'
            data = pytesseract.image_to_data(
                image, lang='chi_sim+eng',
                config=custom_config,
                output_type=pytesseract.Output.DICT,
            )
            n_boxes = len(data['text'])
            for i in range(n_boxes):
                line = ''.join(
                    data['text'][j].strip()
                    for j in range(i, min(i + 25, n_boxes))
                    if data['text'][j].strip()
                )
                if id_number in line or (len(line) >= 15 and id_number[:15] in line):
                    idxs = [
                        j for j in range(i, min(i + 25, n_boxes))
                        if data['text'][j].strip()
                    ]
                    if not idxs:
                        continue
                    left = min(data['left'][k] for k in idxs)
                    top = min(data['top'][k] for k in idxs)
                    right = max(data['left'][k] + data['width'][k] for k in idxs)
                    bottom = max(data['top'][k] + data['height'][k] for k in idxs)
                    pad = 16
                    return [{
                        'x': max(0, left - pad),
                        'y': max(0, top - pad),
                        'width': min(w, right - left + 2 * pad),
                        'height': min(h, bottom - top + 2 * pad),
                        'text': line[:20],
                    }]
        except Exception as e:
            self.logger.debug(f"PSM7 位置降级失败: {str(e)}")
        return []

    def _detect_with_pdfplumber(self, pdf_path: str) -> Dict[str, Any]:
        """
        使用 pdfplumber 提取文本的降级路径（主路径为 PyMuPDF + 全页 pytesseract）。
        """
        detected_ids = []
        page_results = []

        with pdfplumber.open(pdf_path) as pdf:
            total_pages = len(pdf.pages)
            self.logger.info(f"PDF总页数: {total_pages}")

            for page_num, page in enumerate(pdf.pages):
                # 提取页面文本
                text = page.extract_text() or ""

                ids_on_page = list(
                    set(self.id_detector.detect_ids(text))
                    | set(self.id_detector.find_ids_loose_18(text))
                )

                if ids_on_page:
                    detected_ids.extend(ids_on_page)

                    # 获取身份证位置信息
                    ids_with_pos = self.id_detector.detect_ids_with_positions(text)

                    page_results.append({
                        'page_number': page_num + 1,
                        'text': text[:500] + "..." if len(text) > 500 else text,
                        'detected_ids': ids_on_page,
                        'id_positions': ids_with_pos,
                        'id_count': len(ids_on_page)
                    })

                    self.logger.info(f"  第 {page_num + 1} 页: 检测到 {len(ids_on_page)} 个身份证号码")
                else:
                    page_results.append({
                        'page_number': page_num + 1,
                        'text': text[:500] + "..." if len(text) > 500 else text,
                        'detected_ids': [],
                        'id_positions': [],
                        'id_count': 0
                    })

        # 去重
        unique_ids = list(set(detected_ids))

        return {
            'success': True,
            'file_path': pdf_path,
            'total_pages': total_pages,
            'total_ids': len(detected_ids),
            'unique_ids': len(unique_ids),
            'detected_ids': detected_ids,
            'unique_detected_ids': unique_ids,
            'page_results': page_results,
            'message': f"检测完成。共发现 {len(detected_ids)} 个身份证号码 ({len(unique_ids)} 个唯一)"
        }

    @staticmethod
    def _rect_dedupe_key(r: fitz.Rect) -> Tuple[float, float, float, float]:
        return (round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1))

    def _iter_embedded_images_bgr(self, page) -> List[Tuple[fitz.Rect, np.ndarray]]:
        """页面内嵌 JPEG/PNG 原图分辨率通常高于整页 rasterize，单独 OCR 可补全漏检。"""
        if not PYMUPDF_AVAILABLE or not OCR_AVAILABLE:
            return []
        out: List[Tuple[fitz.Rect, np.ndarray]] = []
        try:
            doc = page.parent
            for im in page.get_images(full=True):
                xref = im[0]
                try:
                    base = doc.extract_image(xref)
                    nparr = np.frombuffer(base["image"], np.uint8)
                    bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                    if bgr is None:
                        continue
                    for pr in page.get_image_rects(xref):
                        out.append((pr, bgr))
                except Exception:
                    continue
        except Exception as e:
            self.logger.debug(f"_iter_embedded_images_bgr: {e}")
        return out

    @staticmethod
    def _map_img_pos_to_pdf_rect(
        bbox_pdf: fitz.Rect, pos: Dict, iw: int, ih: int
    ) -> fitz.Rect:
        """嵌入图内像素坐标 -> 页坐标。"""
        x0 = pos['x'] / iw * bbox_pdf.width + bbox_pdf.x0
        y0 = pos['y'] / ih * bbox_pdf.height + bbox_pdf.y0
        x1 = (pos['x'] + pos['width']) / iw * bbox_pdf.width + bbox_pdf.x0
        y1 = (pos['y'] + pos['height']) / ih * bbox_pdf.height + bbox_pdf.y0
        return fitz.Rect(x0, y0, x1, y1)

    def _ids_from_embedded_images(self, page) -> List[str]:
        """从内嵌证件图中检出身份证号（补全整页 OCR 失败页）。"""
        seen = set()
        found: List[str] = []
        for bbox_pdf, bgr in self._iter_embedded_images_bgr(page):
            ids, _ = self._collect_ids_from_cv2_bgr(bgr)
            for x in ids:
                if x not in seen:
                    seen.add(x)
                    found.append(x)
        return found

    def _pdf_rects_for_id_embedded_images(self, page, id_num: str) -> List[fitz.Rect]:
        rects: List[fitz.Rect] = []
        pr = page.rect
        for bbox_pdf, bgr in self._iter_embedded_images_bgr(page):
            ih, iw = bgr.shape[:2]
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            th = cv2.adaptiveThreshold(
                gray, 255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                11, 2
            )
            for variant in (bgr, cv2.cvtColor(th, cv2.COLOR_GRAY2BGR)):
                for pos in self._get_id_positions_in_image(variant, id_num):
                    rects.append(self._map_img_pos_to_pdf_rect(bbox_pdf, pos, iw, ih))
            # 与整页同尺寸的嵌入图已在 get_pixmap 路径上做过槽位分块，避免重复跑_tesseract
            full_page_embed = (
                abs(bbox_pdf.width - pr.width) < 3.0
                and abs(bbox_pdf.height - pr.height) < 3.0
            )
            if not full_page_embed:
                for pos in self._append_positions_from_tiles_and_layout_slots(bgr, id_num):
                    rects.append(self._map_img_pos_to_pdf_rect(bbox_pdf, pos, iw, ih))
        # PDF 坐标下去重
        seen = set()
        uniq: List[fitz.Rect] = []
        for r in rects:
            k = self._rect_dedupe_key(r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        return uniq

    def _get_ocr_pdf_rects_for_id(self, page, id_num: str) -> List[fitz.Rect]:
        """将全页 OCR 得到的号码像素框映射为 PDF 坐标（用于扫描件/证件图）。"""
        if not OCR_AVAILABLE or not id_num:
            return []
        try:
            s = self.ocr_render_scale
            mat = fitz.Matrix(s, s)
            pix = page.get_pixmap(matrix=mat)
            nparr = np.frombuffer(pix.tobytes("png"), np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            if image is None:
                return []
            ih, iw = image.shape[:2]
            pw, ph = page.rect.width, page.rect.height

            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            thresh = cv2.adaptiveThreshold(
                gray, 255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                11, 2
            )
            # 与检测阶段 _collect_ids_from_cv2_bgr 一致：多图尝试字框对齐
            variants = [
                image,
                cv2.cvtColor(thresh, cv2.COLOR_GRAY2BGR),
                cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR),
            ]
            positions: List[Dict] = []
            for img in variants:
                positions.extend(self._get_id_positions_in_image(img, id_num))
            positions.extend(self._append_positions_from_tiles_and_layout_slots(variants[0], id_num))
            positions = self._dedupe_image_positions(positions)
            out: List[fitz.Rect] = []
            for pos in positions:
                x0 = pos['x'] / iw * pw
                y0 = pos['y'] / ih * ph
                x1 = (pos['x'] + pos['width']) / iw * pw
                y1 = (pos['y'] + pos['height']) / ih * ph
                out.append(fitz.Rect(x0, y0, x1, y1))
            out.extend(self._pdf_rects_for_id_embedded_images(page, id_num))
            # 合并整页与嵌入图结果，PDF 下去重（避免同一位置两框）
            seen_k = set()
            uniq_out: List[fitz.Rect] = []
            for r in out:
                k = self._rect_dedupe_key(r)
                if k not in seen_k:
                    seen_k.add(k)
                    uniq_out.append(r)
            return uniq_out
        except Exception as e:
            self.logger.debug(f"_get_ocr_pdf_rects_for_id: {e}")
            return []

    @staticmethod
    def _merge_overlapping_pdf_rects(rects: List[fitz.Rect]) -> List[fitz.Rect]:
        """合并 heavily overlapping 的擦除框，减少整页图+嵌入图重复命中。"""
        if not rects:
            return []
        out: List[fitz.Rect] = []
        for r in rects:
            merged = False
            for i, e in enumerate(out):
                inter = r & e
                if inter.is_empty:
                    continue
                a1, a2 = abs(r), abs(e)
                if a1 <= 0 or a2 <= 0:
                    continue
                smaller = min(a1, a2)
                if smaller > 0 and abs(inter) / smaller > 0.35:
                    out[i] = r | e
                    merged = True
                    break
            if not merged:
                out.append(r)
        return out

    def _expand_id_redact_rect(self, page, r: fitz.Rect) -> fitz.Rect:
        """
        精确扩展矩形：仅添加最小padding保证擦除效果，禁止涂黑整行。
        """
        pr = page.rect
        # 精确padding：仅保证视觉整洁，不扩大擦除范围
        pad_l, pad_t, pad_r, pad_b = 2.0, 2.0, 4.0, 2.0
        x0, y0, x1, y1 = r.x0, r.y0, r.x1, r.y1

        # 安全检查：擦除矩形宽度禁止超过页面宽度的50%
        page_half_width = pr.width * 0.5
        w = x1 - x0

        # 如果扩展后宽度超过页面一半，使用精确宽度而不扩展
        proposed_w_with_padding = w + pad_l + pad_r
        if proposed_w_with_padding > page_half_width:
            # 放弃扩展，使用精确坐标+最小padding
            x0 -= pad_l
            x1 += pad_r
            y0 -= pad_t
            y1 += pad_b
        else:
            # 正常扩展（仍然保持紧凑）
            x0 -= pad_l
            x1 += pad_r
            y0 -= pad_t
            y1 += pad_b

        return (fitz.Rect(x0, y0, x1, y1) & pr)

    def _collect_redact_rects(
        self, page, ids: List[str], skip_embed_ocr: bool = False
    ) -> List[fitz.Rect]:
        """文本层 search_for + 嵌入图片OCR，合并去重。
        当 skip_embed_ocr=True 时跳过嵌入图 OCR（由检测阶段位置替代）。
        """
        seen = set()
        rects: List[fitz.Rect] = []

        for id_num in ids:
            try:
                for r in page.search_for(id_num):
                    k = self._rect_dedupe_key(r)
                    if k not in seen:
                        seen.add(k)
                        rects.append(r)
            except Exception:
                continue

        if self.enable_ocr and OCR_AVAILABLE and not skip_embed_ocr:
            for id_num in ids:
                for r in self._pdf_rects_for_id_embedded_images(page, id_num):
                    k = self._rect_dedupe_key(r)
                    if k not in seen:
                        seen.add(k)
                        rects.append(r)

        return rects

    def _mask_pdf(self, input_path: str, output_path: Optional[str],
                  detection_result: Dict, options: Dict) -> Dict[str, Any]:
        """
        对PDF中的身份证号码进行脱敏处理。
        使用 new_doc + show_pdf_page 复制页面后在副本上 apply_redactions，
        保存前对膨胀的 PNG 图片做 JPEG 重压缩，配合 garbage/deflate 压缩保存。
        """
        if not PYMUPDF_AVAILABLE:
            return {'success': False, 'error': 'PyMuPDF不可用，无法进行脱敏处理'}

        try:
            self.logger.info(f"开始脱敏处理: {input_path}")

            all_ids = detection_result.get('unique_detected_ids', [])
            if not all_ids:
                return {'success': True, 'output_path': output_path,
                        'detection_result': detection_result, 'message': '未检测到身份证号码，无需脱敏'}

            doc = fitz.open(input_path)
            page_results = detection_result.get('page_results', [])

            self._page_cache = PageImageCache(self.ocr_render_scale)

            new_doc = fitz.open()
            total_masked = 0

            for page_num, page in enumerate(doc):
                rect = page.rect
                pr = page_results[page_num] if page_num < len(page_results) else {}
                page_ids = pr.get('detected_ids') or []

                new_page = new_doc.new_page(width=rect.width, height=rect.height)
                self._copy_page_to_new(page, new_page)

                if not page_ids:
                    continue

                has_detection_pos = bool(pr.get('embed_positions')) or bool(pr.get('id_positions'))
                rects = self._collect_redact_rects(page, page_ids, skip_embed_ocr=has_detection_pos)

                embed_positions = pr.get('embed_positions', [])
                for pos_info in embed_positions:
                    r = pos_info.get('rect')
                    if r and isinstance(r, fitz.Rect):
                        rects.append(r)
                        self.logger.debug(
                            f"  第 {page_num + 1} 页: 使用预计算嵌入图片位置 {self._id_log_label(pos_info.get('id', ''))}"
                        )

                id_positions = pr.get('id_positions', [])
                for pos_info in id_positions:
                    if isinstance(pos_info, tuple) and len(pos_info) == 2:
                        _, pos = pos_info
                        if isinstance(pos, fitz.Rect):
                            rects.append(pos)
                    elif isinstance(pos_info, dict) and 'rect' in pos_info:
                        r = pos_info['rect']
                        if isinstance(r, fitz.Rect):
                            rects.append(r)

                safe_rects = []
                page_half_w = page.rect.width * 0.5
                for r in rects:
                    if r.width > page_half_w:
                        self.logger.warning(
                            f"  第 {page_num + 1} 页: 跳过过宽矩形 {r.width:.1f}pt "
                            f"(页面宽度 {page.rect.width:.1f}pt 的 {r.width/page.rect.width*100:.1f}%)"
                        )
                        continue
                    safe_rects.append(r)
                rects = self._merge_overlapping_pdf_rects(safe_rects)

                if not rects:
                    self.logger.debug(
                        f"  第 {page_num + 1} 页: 未定位到有效矩形，跳过擦除"
                    )
                    continue

                for r in rects:
                    er = self._expand_id_redact_rect(page, r)
                    new_page.add_redact_annot(er, fill=self.redact_fill)
                new_page.apply_redactions(images=2, graphics=1, text=0)
                total_masked += len(rects)
                self.logger.debug(
                    f"  第 {page_num + 1} 页: 擦除 {len(rects)} 处"
                )

            self._page_cache.clear()

            # 图片重压缩：apply_redactions 会把 JPEG 解码后以 PNG 写回，
            # 这里把膨胀的 PNG 大图重新编码为 JPEG 以控制体积。
            self._recompress_images(new_doc)

            # 保存：garbage=4 回收无用对象，deflate 压缩流，clean 清理内容流
            if not output_path:
                output_path = input_path
            output_dir = os.path.dirname(output_path)
            if output_dir:
                FileUtils.ensure_directory(output_dir)

            save_future = ThreadPoolExecutor(max_workers=1).submit(
                new_doc.save, output_path,
                garbage=4, deflate=True, clean=True,
            )
            save_future.result()

            input_size = os.path.getsize(input_path)
            output_size = os.path.getsize(output_path)
            ratio = output_size / input_size * 100 if input_size else 0
            self.logger.info(
                f"脱敏后的PDF已保存: {output_path}  "
                f"({input_size/1024:.0f}KB → {output_size/1024:.0f}KB, {ratio:.0f}%)"
            )

            doc.close()
            new_doc.close()

            detection_result['message'] = (
                f"脱敏完成。共处理 {total_masked} 处文本/图像遮盖操作"
            )
            post_val = None
            if output_path and os.path.isfile(output_path):
                post_val = self.validate_no_plaintext_ids(output_path)
                detection_result['post_mask_validation'] = post_val
                if post_val.get('remaining_count', 0) > 0:
                    self.logger.warning(
                        "脱敏后文本层校验仍发现身份证模式: %s",
                        post_val.get('message'),
                    )

            return {
                'success': True,
                'output_path': output_path,
                'detection_result': detection_result,
                'total_masked': total_masked,
                'message': detection_result['message'],
                'post_mask_validation': post_val,
            }

        except Exception as e:
            error_msg = f"脱敏处理失败: {str(e)}"
            self.logger.error(error_msg, exc_info=True)
            import traceback
            traceback.print_exc()
            return {'success': False, 'error': error_msg}

    # ------------------------------------------------------------------
    # 图片重压缩：apply_redactions(images=2) 会将 JPEG 图片解码后以
    # PNG 无损写回，导致体积暴增。此方法将大图片重新编码为 JPEG。
    # ------------------------------------------------------------------

    def _recompress_images(self, doc, jpeg_quality: int = 85,
                           min_pixels: int = 100_000) -> None:
        """遍历文档中所有嵌入图片，将大尺寸非 JPEG 图片重编码为 JPEG。
        跳过遮罩图片和已经是 JPEG 的图片。
        """
        import io
        from PIL import Image as PILImage

        smask_xrefs: set = set()
        seen_xrefs: set = set()
        recompressed = 0
        saved_bytes = 0

        # 第一轮：收集所有被引用为 SMask 的 xref，这些不能转 JPEG
        for page in doc:
            for img_info in page.get_images(full=True):
                smask_xref = img_info[1]
                if smask_xref:
                    smask_xrefs.add(smask_xref)

        for page in doc:
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)

                try:
                    if xref in smask_xrefs:
                        continue

                    # 跳过模板遮罩
                    im_key = doc.xref_get_key(xref, "ImageMask")
                    if im_key[0] != "null" and im_key[1].lower() == "true":
                        continue

                    cur_filter = doc.xref_get_key(xref, "Filter")[1]
                    if "/DCTDecode" in cur_filter:
                        continue

                    pix = fitz.Pixmap(doc, xref)
                    if pix.width * pix.height < min_pixels:
                        pix = None
                        continue

                    old_size = len(doc.xref_stream_raw(xref))

                    # 去掉 alpha 通道
                    if pix.alpha:
                        pix = fitz.Pixmap(fitz.csRGB, pix)

                    w, h = pix.width, pix.height

                    if pix.n == 1:
                        img = PILImage.frombytes("L", (w, h), pix.samples)
                        pdf_cs = "/DeviceGray"
                    elif pix.n == 3:
                        img = PILImage.frombytes("RGB", (w, h), pix.samples)
                        pdf_cs = "/DeviceRGB"
                    elif pix.n == 4:
                        img = PILImage.frombytes("CMYK", (w, h), pix.samples)
                        img = img.convert("RGB")
                        pdf_cs = "/DeviceRGB"
                    else:
                        pix = None
                        continue

                    pix = None

                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
                    jpeg_data = buf.getvalue()

                    doc.update_stream(xref, jpeg_data, compress=False)
                    doc.xref_set_key(xref, "Filter", "/DCTDecode")
                    doc.xref_set_key(xref, "ColorSpace", pdf_cs)
                    doc.xref_set_key(xref, "BitsPerComponent", "8")
                    doc.xref_set_key(xref, "DecodeParms", "null")
                    doc.xref_set_key(xref, "Width", str(w))
                    doc.xref_set_key(xref, "Height", str(h))

                    saved_bytes += old_size - len(jpeg_data)
                    recompressed += 1

                except Exception as e:
                    self.logger.debug(f"图片 xref={xref} 重压缩跳过: {e}")
                    continue

        if recompressed:
            self.logger.info(
                f"图片重压缩: {recompressed} 张图片, "
                f"节省约 {saved_bytes / 1024 / 1024:.1f}MB"
            )

    def _copy_page_to_new(self, src_page, dst_page):
        """将源页面内容复制到目标页面"""
        try:
            # 使用show_pdf_page复制页面内容
            dst_page.show_pdf_page(dst_page.rect, src_page.parent, src_page.number)
        except Exception:
            # 如果show_pdf_page失败，尝试直接复制文本
            try:
                text = src_page.get_text()
                if text:
                    dst_page.insert_text(fitz.Point(10, 50), text[:1000], fontsize=10)
            except Exception:
                pass

    def _render_page_with_mask(self, page, mask_char: str):
        """渲染页面并应用掩码"""
        if not OCR_AVAILABLE:
            return None

        try:
            s = self.ocr_render_scale
            mat = fitz.Matrix(s, s)
            pix = page.get_pixmap(matrix=mat)
            img_data = pix.tobytes("png")

            nparr = np.frombuffer(img_data, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if image is None:
                return None

            orig_h, orig_w = image.shape[:2]

            ids_found, _ = self._collect_ids_from_cv2_bgr(image)
            if not ids_found:
                return pix

            drew = False
            for id_num in ids_found:
                positions = self._get_id_positions_in_image(image, id_num)

                for pos in positions:
                    x1 = int(pos['x'])
                    y1 = int(pos['y'])
                    x2 = int(pos['x'] + pos['width'])
                    y2 = int(pos['y'] + pos['height'])

                    x1 = max(0, x1 - 10)
                    y1 = max(0, y1 - 10)
                    x2 = min(orig_w, x2 + 10)
                    y2 = min(orig_h, y2 + 10)

                    cv2.rectangle(image, (x1, y1), (x2, y2), (255, 255, 255), -1)
                    drew = True

            # 已识别到身份证号但无法对齐字框时，降级遮盖页面下方区域（表单常见位置）
            if ids_found and not drew:
                y0 = int(orig_h * 0.52)
                cv2.rectangle(image, (0, y0), (orig_w, orig_h), (255, 255, 255), -1)
                self.logger.debug("  图像脱敏: 使用底部带状降级遮盖")

            _, encoded = cv2.imencode('.png', image)
            return fitz.Pixmap(bytes(encoded))

        except Exception as e:
            self.logger.debug(f"渲染掩码页面失败: {str(e)}")
            return None

    def _mask_page_text_layer(self, page, ids_with_pos: List[Tuple[str, Tuple[int, int]]], mask_char: str) -> int:
        """
        文本层身份证号码：橡皮擦效果——仅移除并用白色填充，不写入星号或替代文字。
        单次处理：收集所有矩形 -> 一次性添加所有标注 -> 一次性应用
        """
        # 第一步：收集所有需要擦除的矩形
        all_rects = []
        processed_ids = set()
        for id_num, (start, end) in ids_with_pos:
            if id_num in processed_ids:
                continue
            processed_ids.add(id_num)

            matches = page.search_for(id_num)
            if not matches:
                continue

            for m in matches:
                # 安全检查：矩形宽度不超过页面宽度的50%
                if m.width > page.rect.width * 0.5:
                    self.logger.warning(
                        f"  跳过过宽矩形 {m.width:.1f}pt (页面宽度 {page.rect.width:.1f}pt) "
                        f"- 可能误伤，请检查坐标"
                    )
                    continue
                all_rects.append(m)

        if not all_rects:
            return 0

        # 第二步：一次性添加所有擦除标注
        for r in all_rects:
            page.add_redact_annot(r, fill=self.redact_fill)

        # 第三步：一次性应用所有擦除
        page.apply_redactions(images=2, graphics=1, text=0)

        return len(all_rects)

    def _mask_page_image_layer(self, page, mask_char: str) -> int:
        """
        掩码页面图像层的身份证号码（使用OCR）

        Args:
            page: PyMuPDF页面对象
            mask_char: 掩码字符

        Returns:
            掩码处理的数量
        """
        if not OCR_AVAILABLE:
            return 0

        try:
            # 获取页面尺寸
            page_rect = page.rect
            page_width = page_rect.width
            page_height = page_rect.height

            s = self.ocr_render_scale
            mat = fitz.Matrix(s, s)
            pix = page.get_pixmap(matrix=mat)
            img_data = pix.tobytes("png")

            nparr = np.frombuffer(img_data, np.uint8)
            image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

            if image is None:
                return 0

            orig_h, orig_w = image.shape[:2]
            scale_x = page_width / orig_w
            scale_y = page_height / orig_h

            ids_found, _ = self._collect_ids_from_cv2_bgr(image)
            if not ids_found:
                return 0

            # 获取每个身份证的位置并在图像上绘制遮盖
            total_masked = 0

            for id_num in ids_found:
                positions = self._get_id_positions_in_image(image, id_num)

                for pos in positions:
                    # 转换坐标
                    x1 = int(pos['x'])
                    y1 = int(pos['y'])
                    x2 = int(pos['x'] + pos['width'])
                    y2 = int(pos['y'] + pos['height'])

                    # 扩展区域
                    x1 = max(0, x1 - 10)
                    y1 = max(0, y1 - 10)
                    x2 = min(orig_w, x2 + 10)
                    y2 = min(orig_h, y2 + 10)

                    # 绘制白色填充矩形
                    cv2.rectangle(image, (x1, y1), (x2, y2), (255, 255, 255), -1)

                total_masked += 1
                self.logger.debug(f"  图像层脱敏: {self._id_log_label(id_num)}")

            # 将修改后的OpenCV图像转换为PyMuPDF Pixmap
            _, encoded = cv2.imencode('.png', image)
            processed_pix = fitz.Pixmap(bytes(encoded))

            # 在页面上插入修改后的图像（覆盖在上面）
            # 使用overlay=True将其放在最上层
            page.insert_image(
                page_rect,
                pixmap=processed_pix,
                overlay=True
            )

            return total_masked

        except Exception as e:
            self.logger.debug(f"图像层脱敏失败: {str(e)}")
            return 0

    def process_file(self, input_path: str, output_path: Optional[str] = None,
                    mask: bool = False, **kwargs) -> Dict[str, Any]:
        """
        处理单个PDF文件

        Args:
            input_path: 输入文件路径
            output_path: 输出文件路径（可选）
            mask: 是否进行脱敏处理
            **kwargs: 其他选项

        Returns:
            处理结果
        """
        # 合并选项
        options = {**self.options, **kwargs}

        # 验证输入文件
        is_valid, message = ValidationUtils.is_valid_file_path(input_path, check_exists=True)
        if not is_valid:
            return {
                'success': False,
                'error': f"输入文件无效: {message}",
                'input_path': input_path,
                'output_path': output_path
            }

        # 生成输出路径
        if not output_path:
            if mask:
                # 如果需要脱敏，添加后缀
                output_path = FileUtils.get_output_filename(input_path, options['output_suffix'])
            else:
                # 只检测不修改，不需要输出文件
                output_path = None

        # 验证输出路径（如果提供）
        if output_path:
            is_valid, message = ValidationUtils.is_valid_output_path(output_path, input_path)
            if not is_valid:
                return {
                    'success': False,
                    'error': f"输出路径无效: {message}",
                    'input_path': input_path,
                    'output_path': output_path
                }

        # 检测PDF中的身份证号码
        detection_result = self.detect_ids_in_pdf(input_path)

        if not detection_result['success']:
            return detection_result

        # 跨页搜索：在未检出页面查找已知 ID（社保编号表格等场景）
        if detection_result.get('unique_detected_ids'):
            self._enrich_cross_page_ids(detection_result, input_path)

        # 如果需要脱敏，执行脱敏处理
        mask_performed = False
        if mask and detection_result['detected_ids']:
            mask_result = self._mask_pdf(input_path, output_path, detection_result, options)
            if mask_result['success']:
                mask_performed = True
                detection_result = mask_result['detection_result']
                output_path = mask_result.get('output_path', output_path)
            else:
                return {
                    'success': False,
                    'error': mask_result.get('error', '脱敏处理失败'),
                    'input_path': input_path,
                    'detection_result': detection_result
                }

        # 准备返回结果
        result = {
            'success': True,
            'input_path': input_path,
            'output_path': output_path,
            'mask_requested': mask,
            'mask_performed': mask_performed,
            'detection_result': detection_result,
            'message': detection_result['message'],
            'post_mask_validation': detection_result.get('post_mask_validation'),
        }

        # 如果有检测到身份证号码，显示统计信息（日志不输出完整身份证号）
        if detection_result['detected_ids']:
            n_unique = len(detection_result.get('unique_detected_ids', []))
            if mask_performed:
                self.logger.info(f"脱敏完成: {detection_result['message']}")
                self.logger.info(f"  涉及唯一身份证号数量: {n_unique}")
                pv = detection_result.get('post_mask_validation')
                if pv:
                    self.logger.info(f"  文本层复核: {pv.get('message', '')}")
            else:
                self.logger.info(f"检测完成: {detection_result['message']}")
                self.logger.info(f"  涉及唯一身份证号数量: {n_unique}")
        else:
            self.logger.info("未检测到身份证号码")

        return result

    def process_directory(self, input_dir: str, output_dir: Optional[str] = None,
                         recursive: bool = False, mask: bool = False, **kwargs) -> Dict[str, Any]:
        """
        处理目录中的所有PDF文件

        Args:
            input_dir: 输入目录路径
            output_dir: 输出目录路径（可选）
            recursive: 是否递归处理子目录
            mask: 是否进行脱敏处理
            **kwargs: 其他选项

        Returns:
            批量处理结果
        """
        # 验证输入目录
        is_valid, message = ValidationUtils.is_valid_directory(input_dir)
        if not is_valid:
            return {
                'success': False,
                'error': f"输入目录无效: {message}",
                'input_dir': input_dir,
                'processed_files': []
            }

        # 确保输出目录存在
        if output_dir:
            FileUtils.ensure_directory(output_dir)
            is_valid, message = ValidationUtils.is_valid_directory(output_dir)
            if not is_valid:
                return {
                    'success': False,
                    'error': f"输出目录无效: {message}",
                    'input_dir': input_dir,
                    'output_dir': output_dir,
                    'processed_files': []
                }

        # 列出PDF文件
        pdf_files = FileUtils.list_pdf_files(input_dir, recursive)

        if not pdf_files:
            return {
                'success': True,
                'message': f"在目录 {input_dir} 中未找到PDF文件",
                'input_dir': input_dir,
                'total_files': 0,
                'processed_files': []
            }

        self.logger.info(f"找到 {len(pdf_files)} 个PDF文件")

        # 批量处理
        results = []
        progress = ProgressLogger(self.logger, total=len(pdf_files), description="批量处理PDF文件")
        progress.start()

        for pdf_file in pdf_files:
            # 生成输出路径
            if output_dir:
                rel_path = os.path.relpath(pdf_file, input_dir)
                output_path = os.path.join(output_dir, rel_path)
            else:
                output_path = None

            # 处理单个文件
            result = self.process_file(pdf_file, output_path, mask, **kwargs)
            result['file_path'] = pdf_file
            results.append(result)

            progress.update(1, f"处理: {os.path.basename(pdf_file)}")

        # 统计结果
        successful = sum(1 for r in results if r['success'])
        failed = len(results) - successful
        total_ids = sum(len(r.get('detection_result', {}).get('detected_ids', [])) for r in results if r['success'])

        progress.complete(f"成功: {successful}, 失败: {failed}, 总身份证号码: {total_ids}")

        return {
            'success': True,
            'input_dir': input_dir,
            'output_dir': output_dir,
            'total_files': len(pdf_files),
            'successful_files': successful,
            'failed_files': failed,
            'total_ids_detected': total_ids,
            'processed_files': results,
            'message': f"批量处理完成。成功: {successful}/{len(pdf_files)}, 失败: {failed}, 检测到 {total_ids} 个身份证号码"
        }


def test_processor():
    """测试PDF处理器"""
    print("测试PDF处理器功能")

    # 创建处理器
    processor = PDFProcessor()

    # 测试文件（使用当前目录中的PDF文件，如果存在）
    test_files = [
        "test.pdf",  # 需要存在的测试文件
        __file__,    # 当前文件（不是PDF，用于测试错误处理）
    ]

    for test_file in test_files:
        print(f"\n测试文件: {test_file}")

        if os.path.exists(test_file):
            result = processor.detect_ids_in_pdf(test_file)
            if result['success']:
                print(f"  成功: {result['message']}")
                if result['detected_ids']:
                    print(f"  检测到的身份证号码: {result['unique_detected_ids']}")
            else:
                print(f"  失败: {result['error']}")
        else:
            print(f"  文件不存在，跳过测试")

    # 测试处理函数
    print("\n测试process_file函数:")
    if os.path.exists(__file__):
        result = processor.process_file(__file__, mask=False)
        print(f"  结果: {result.get('message', 'N/A')}")


if __name__ == "__main__":
    test_processor()