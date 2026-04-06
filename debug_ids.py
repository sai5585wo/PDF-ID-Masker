#!/usr/bin/env python3
"""Debug脚本：导出测试PDF中所有身份证号码及其坐标为JSON"""

import json
import sys
from pathlib import Path

# 添加项目根目录到Python路径
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from pdf_id_eraser.core.pdf_processor import PDFProcessor


def rect_to_dict(rect):
    """将fitz.Rect转换为字典"""
    if rect is None:
        return None
    if hasattr(rect, 'x0'):
        return {'x0': float(rect.x0), 'y0': float(rect.y0), 'x1': float(rect.x1), 'y1': float(rect.y1)}
    return str(rect)


def main():
    pdf_path = "test_pdfs/测试文件.pdf"
    output_path = "debug_ids_output.json"

    processor = PDFProcessor(config={'enable_ocr': True})

    print(f"检测PDF: {pdf_path}")
    result = processor.detect_ids_in_pdf(pdf_path)

    if not result['success']:
        print(f"检测失败: {result.get('error', 'Unknown error')}")
        sys.exit(1)

    # 构建详细输出
    debug_info = {
        'file': pdf_path,
        'total_pages': result['total_pages'],
        'total_ids_found': result['total_ids'],
        'unique_ids': result['unique_ids'],
        'pages': []
    }

    for page_result in result.get('page_results', []):
        page_info = {
            'page_number': page_result['page_number'],
            'id_count': page_result['id_count'],
            'detected_ids': page_result['detected_ids'],
            'ids_from_text': page_result.get('ids_from_text', []),
            'ids_ocr_only': page_result.get('ids_ocr_only', []),
            'ocr_used': page_result.get('ocr_used', False),
            'id_positions': [],
            'embed_positions': page_result.get('embed_positions', []),
        }

        # 文本层位置
        for id_pos in page_result.get('id_positions', []):
            if isinstance(id_pos, tuple) and len(id_pos) == 2:
                id_num, pos = id_pos
                if isinstance(pos, tuple) and len(pos) == 2:
                    page_info['id_positions'].append({
                        'id': id_num,
                        'type': 'text',
                        'start': pos[0],
                        'end': pos[1]
                    })
                elif hasattr(pos, 'x0'):
                    page_info['id_positions'].append({
                        'id': id_num,
                        'type': 'rect',
                        'rect': {'x0': pos.x0, 'y0': pos.y0, 'x1': pos.x1, 'y1': pos.y1}
                    })
                else:
                    page_info['id_positions'].append({
                        'id': id_num,
                        'type': str(type(pos)),
                        'pos': str(pos)
                    })

        # 嵌入图片位置（清洗Rect对象）
        cleaned_embed_positions = []
        for emb_pos in page_result.get('embed_positions', []):
            cleaned = {
                'id': emb_pos.get('id', 'unknown'),
                'page': emb_pos.get('page'),
                'rect': rect_to_dict(emb_pos.get('rect'))
            }
            cleaned_embed_positions.append(cleaned)
        page_info['embed_positions'] = cleaned_embed_positions

        debug_info['pages'].append(page_info)

    # 写入JSON
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(debug_info, f, ensure_ascii=False, indent=2)

    print(f"\n已导出到: {output_path}")
    print(f"总页数: {debug_info['total_pages']}")
    print(f"总ID数: {debug_info['total_ids_found']}")
    print(f"唯一ID数: {debug_info['unique_ids']}")

    for page in debug_info['pages']:
        print(f"\n第{page['page_number']}页: {page['id_count']}个ID")
        for pos in page['id_positions']:
            print(f"  - {pos}")


if __name__ == "__main__":
    main()