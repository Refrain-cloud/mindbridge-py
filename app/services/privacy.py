import re


class PrivacySanitizer:
    patterns = [
        re.compile(r"\b\d{17}[\dXx]\b"),
        re.compile(r"\b\d{16,19}\b"),
        re.compile(r"1[3-9]\d{9}"),
        re.compile(r"\b0\d{2,3}-?\d{7,8}\b"),
        re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
        re.compile(r"(?i)\b(?:qq|wechat|微信|企鹅)\s*[:：]?\s*[A-Za-z0-9_-]{5,20}\b"),
    ]

    def sanitize(self, text: str) -> str:
        sanitized = text or ""
        for pattern in self.patterns:
            sanitized = pattern.sub("[已脱敏]", sanitized)
        return sanitized

