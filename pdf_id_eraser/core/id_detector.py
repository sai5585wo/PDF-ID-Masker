"""
身份证号码检测器
用于检测中国身份证号码（18位，最后一位可能是X）
"""

import re
from typing import List, Tuple, Optional


class IDDetector:
    """中国身份证号码检测器"""

    # 中国身份证号码正则表达式
    # 格式：1-6位地区码，7-14位出生日期（YYYYMMDD），15-17位顺序码，18位校验码（0-9或X）
    # 边界不用 \\b：OCR 常见「_441421…」，下划线与数字同属 \\w，\\b 无法匹配；改用
    # (?<![0-9]) / (?![0-9]) 保证不与更长数字串粘连。
    ID_PATTERN = (
        r'(?<![0-9])'
        r'[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]'
        r'(?![0-9])'
    )

    # 与 ID_PATTERN 本体相同，用于在「仅数字+X」拼接串上滑动匹配（OCR 乱码场景）
    ID_INNER_PATTERN_STR = (
        r'[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]'
    )

    # 全页 OCR 宽松匹配：连续 18 位（末位可为 X），须再配合校验位过滤
    LOOSE_18_PATTERN = re.compile(r'(?<![0-9])(\d{17}[\dXx])(?![0-9])')

    def __init__(self, validate_check_digit: bool = False):
        """
        初始化身份证检测器

        Args:
            validate_check_digit: 是否验证校验位（默认False，只验证格式）
        """
        self.validate_check_digit = validate_check_digit
        self.regex = re.compile(self.ID_PATTERN)
        self._inner_regex = re.compile(self.ID_INNER_PATTERN_STR)
        self._loose_18 = self.LOOSE_18_PATTERN

    def find_ids_loose_18(self, text: str) -> List[str]:
        """
        用 \\d{17}[\\dXx] 在全页 OCR 文本中查找，并校验校验位（抑制日期/条码误拼）。
        """
        if not text:
            return []
        found: List[str] = []
        seen = set()
        for m in self._loose_18.finditer(text):
            s = m.group(1)
            if not self._validate_check_digit(s):
                continue
            if s not in seen:
                seen.add(s)
                found.append(s)
        return found

    def detect_ids(self, text: str) -> List[str]:
        """
        从文本中检测所有身份证号码

        Args:
            text: 输入文本

        Returns:
            检测到的身份证号码列表
        """
        if not text:
            return []

        # 使用正则表达式查找所有匹配
        matches = self.regex.findall(text)

        if not self.validate_check_digit:
            return matches

        # 如果需要验证校验位，过滤掉校验位不正确的
        valid_ids = []
        for id_num in matches:
            if self._validate_check_digit(id_num):
                valid_ids.append(id_num)

        return valid_ids

    def detect_ids_from_ocr_noise(self, text: str) -> List[str]:
        """
        从 OCR 混有乱码的文本中恢复身份证号：去掉非数字字符后，在拼接串上滑动窗口匹配。
        用于「证件号码」等字段被 OCR 打断、夹杂字母的情况。

        滑动匹配极易误命中日期/条码拼接，故此处**一律校验校验位**，与全局 validate_check_digit 无关。
        优先仅在含「身份证/证件号码」等提示语的行上滑动；若无此类行再退回全文（证件大图 OCR 无中文时）。
        """
        if not text:
            return []
        line_hints = (
            '身份证', '证件号', '公民身份', '参保', '缴费', '证明',
            '姓名', '法人', '授权', '任命', '负责人',
        )
        lines = [
            ln for ln in text.replace('\r', '\n').split('\n')
            if any(h in ln for h in line_hints)
        ]
        scan_text = '\n'.join(lines) if lines else text
        compact = re.sub(r'[^0-9Xx]', '', scan_text)
        if len(compact) < 18:
            return []
        found: List[str] = []
        seen = set()
        for i in range(len(compact) - 17):
            chunk = compact[i : i + 18]
            if not self._inner_regex.fullmatch(chunk):
                continue
            if not self._validate_check_digit(chunk):
                continue
            if chunk not in seen:
                seen.add(chunk)
                found.append(chunk)
        return found

    def detect_ids_with_positions(self, text: str) -> List[Tuple[str, Tuple[int, int]]]:
        """
        从文本中检测身份证号码及其位置

        Args:
            text: 输入文本

        Returns:
            列表，每个元素为(身份证号码, (开始位置, 结束位置))
        """
        if not text:
            return []

        results = []
        for match in self.regex.finditer(text):
            id_num = match.group()
            start_pos = match.start()
            end_pos = match.end()

            if self.validate_check_digit and not self._validate_check_digit(id_num):
                continue

            results.append((id_num, (start_pos, end_pos)))

        return results

    def _validate_check_digit(self, id_number: str) -> bool:
        """
        验证身份证号码校验位（第18位）

        校验规则：
        1. 将前17位数字分别乘以不同的权重系数：[7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
        2. 将17个乘积相加得到总和S
        3. 计算余数：S mod 11
        4. 根据余数查表得到校验位：[1, 0, X, 9, 8, 7, 6, 5, 4, 3, 2]

        Args:
            id_number: 身份证号码

        Returns:
            校验位是否正确
        """
        if len(id_number) != 18:
            return False

        # 权重系数
        weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
        # 校验位对应表
        check_table = ['1', '0', 'X', '9', '8', '7', '6', '5', '4', '3', '2']

        try:
            # 计算前17位的加权和
            total = 0
            for i in range(17):
                digit = int(id_number[i])
                total += digit * weights[i]

            # 计算余数并获取预期校验位
            remainder = total % 11
            expected_check_digit = check_table[remainder]

            # 比较校验位（不区分大小写）
            actual_check_digit = id_number[17].upper()
            return actual_check_digit == expected_check_digit

        except (ValueError, IndexError):
            return False

    def mask_id(self, id_number: str, mask_char: str = "*") -> str:
        """
        脱敏身份证号码（隐藏中间部分）

        Args:
            id_number: 身份证号码
            mask_char: 脱敏字符

        Returns:
            脱敏后的身份证号码，格式：前6位 + 8个脱敏字符 + 后4位
        """
        if len(id_number) != 18:
            return id_number

        # 保留前6位（地区码）和后4位（顺序码+校验位）
        masked = id_number[:6] + mask_char * 8 + id_number[14:]
        return masked

    def is_valid_id_format(self, id_number: str) -> bool:
        """
        验证身份证号码格式（不验证校验位）

        Args:
            id_number: 身份证号码

        Returns:
            格式是否正确
        """
        return bool(self.regex.fullmatch(id_number))


def test_detector():
    """测试函数"""
    detector = IDDetector(validate_check_digit=False)

    # 测试文本
    test_text = """
    用户信息：
    姓名：张三
    身份证：110101199003071234
    手机号：13800138000

    另一个用户：
    姓名：李四
    身份证：44030119851212123X
    地址：北京市朝阳区

    无效号码：
    123456789012345678
    110101199013071234  # 无效月份13
    110101199002301234  # 无效日期30（2月）
    """

    print("测试身份证号码检测：")
    ids = detector.detect_ids(test_text)
    print(f"检测到的身份证号码：{ids}")

    print("\n测试带位置的检测：")
    ids_with_pos = detector.detect_ids_with_positions(test_text)
    for id_num, (start, end) in ids_with_pos:
        print(f"  {id_num} 位置：{start}-{end}")

    print("\n测试脱敏：")
    for id_num in ids:
        masked = detector.mask_id(id_num)
        print(f"  {id_num} -> {masked}")

    # 测试校验位验证
    print("\n测试校验位验证：")
    detector_with_check = IDDetector(validate_check_digit=True)

    # 有效校验位号码（示例）
    valid_id = "110101199003071234"  # 注意：这是示例，实际校验位可能不对
    invalid_id = "110101199003071235"  # 故意改错最后一位

    print(f"  {valid_id} 校验位验证：{detector_with_check._validate_check_digit(valid_id)}")
    print(f"  {invalid_id} 校验位验证：{detector_with_check._validate_check_digit(invalid_id)}")


if __name__ == "__main__":
    test_detector()