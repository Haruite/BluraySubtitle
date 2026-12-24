from struct import unpack

from src.core import get_mkvtoolnix_ui_language
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import run_command


def read_vint(f, for_id: bool):
    first_b = f.read(1)
    if not first_b:
        return None, 0

    first = first_b[0]
    mask = 0x80
    length = 1
    while length <= 8 and (first & mask) == 0:
        mask >>= 1
        length += 1
    if length > 8:
        return None, 0

    rest = f.read(length - 1)
    if len(rest) != length - 1:
        return None, 0
    raw = first_b + rest

    if for_id:
        return int.from_bytes(raw, "big"), length

    value = first & (mask - 1)
    for idx in range(1, length):
        value = (value << 8) | raw[idx]

    unknown_size = value == (1 << (7 * length)) - 1
    return (None if unknown_size else value), length


class MKV:
    def __init__(self, path: str):
        self.path = path

    def get_duration(self):
        # Matroska IDs used by mkvinfo:
        # Segment: 0x18538067, Info: 0x1549A966,
        # TimecodeScale: 0x2AD7B1 (default 1000000 ns), Duration: 0x4489 (float)
        SEGMENT_ID = 0x18538067
        INFO_ID = 0x1549A966
        TIMECODE_SCALE_ID = 0x2AD7B1
        DURATION_ID = 0x4489
        DEFAULT_TIMECODE_SCALE = 1000000

        def parse_float(buf: bytes):
            if len(buf) == 4:
                return unpack(">f", buf)[0]
            if len(buf) == 8:
                return unpack(">d", buf)[0]
            return None


        def read_info_duration(f, info_end: int):
            duration = None
            timecode_scale = DEFAULT_TIMECODE_SCALE

            while f.tell() < info_end:
                el_id, id_len = read_vint(f, for_id=True)
                if id_len == 0:
                    break

                el_size, size_len = read_vint(f, for_id=False)
                if size_len == 0:
                    break

                payload_start = f.tell()
                payload_end = info_end if el_size is None else min(info_end, payload_start + el_size)
                if payload_end < payload_start:
                    break
                payload_len = payload_end - payload_start

                if el_id == TIMECODE_SCALE_ID:
                    payload = f.read(payload_len)
                    timecode_scale = (int.from_bytes(payload, "big", signed=False) if payload else 0) or DEFAULT_TIMECODE_SCALE
                elif el_id == DURATION_ID:
                    payload = f.read(payload_len)
                    duration = parse_float(payload)

                f.seek(payload_end)

            if duration is None:
                return None
            return float(duration) * float(timecode_scale) / 1_000_000_000.0

        with open(self.path, "rb") as f:
            try:
                file_size = f.seek(0, 2)
                f.seek(0)
            except OSError:
                file_size = 1 << 63

            while f.tell() < file_size:
                el_id, id_len = read_vint(f, for_id=True)
                if id_len == 0:
                    break

                el_size, size_len = read_vint(f, for_id=False)
                if size_len == 0:
                    break

                payload_start = f.tell()
                payload_end = file_size if el_size is None else min(file_size, payload_start + el_size)
                if payload_end < payload_start:
                    break

                if el_id != SEGMENT_ID:
                    f.seek(payload_end)
                    continue

                while f.tell() < payload_end:
                    child_id, child_id_len = read_vint(f, for_id=True)
                    if child_id_len == 0:
                        break

                    child_size, child_size_len = read_vint(f, for_id=False)
                    if child_size_len == 0:
                        break

                    child_payload_start = f.tell()
                    child_end = payload_end if child_size is None else min(payload_end, child_payload_start + child_size)
                    if child_end < child_payload_start:
                        break

                    if child_id == INFO_ID:
                        duration_seconds = read_info_duration(f, child_end)
                        if duration_seconds is not None:
                            return duration_seconds

                    f.seek(child_end)
                break

        raise RuntimeError(f"Cannot parse MKV duration from EBML: {self.path}")

    def extract_chapters(self) -> str:
        """Capture all editions, UIDs, nested chapters and displays, or an explicitly empty track."""
        result = run_command([require_tool_path("MKV_EXTRACT_PATH"), self.path, 'chapters'], capture_output=True)
        if result.returncode:
            reason = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
            raise RuntimeError(translate_text('Could not read chapters from {path}.').format(path=self.path) + ' ' + reason)
        return result.stdout.decode('utf-8-sig').strip()

    def edit_chapters(self, chapter_path: str) -> None:
        """Replace editions in place. An empty argument removes all chapters."""
        language_options = []
        if chapter_path:
            # Avoid synthesizing language tags on legacy editions or losing explicit BCP 47 tags.
            with open(chapter_path, encoding='utf-8-sig') as document:
                language_options = (['--normalize-language-ietf', 'off'] if '<ChapLanguageIETF>' in document.read()
                                    else ['--disable-language-ietf'])
        command = [require_tool_path("MKV_PROP_EDIT_PATH"), '--ui-language', get_mkvtoolnix_ui_language(),
                   self.path, *language_options, '--chapters', chapter_path]
        if run_command(command).returncode not in (0, 1):
            raise RuntimeError(translate_text('mkvpropedit failed for: {path}').format(path=self.path))


__all__ = ["MKV"]
