"""Locate the documentation shipped with the application."""

from pathlib import Path

from src.core.i18n import translate_text


DOCS_DIRECTORY = Path('docs')
README_PAGES = (Path('README.md'), Path('README.zh-Hans.md'))
DIY_GUIDES = {
    'en': DOCS_DIRECTORY / 'wiki/Blu-ray-DIY.md',
    'zh': DOCS_DIRECTORY / 'wiki/Blu-ray-DIY.zh-Hans.md',
}
ENCODE_GUIDES = {
    'en': DOCS_DIRECTORY / 'wiki/AI-Encode-Assistant.md',
    'zh': DOCS_DIRECTORY / 'wiki/AI-Encode-Assistant.zh-Hans.md',
}


class ProjectDocumentation:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def file(self, relative: Path | str) -> Path:
        path = Path(relative)
        if path.is_absolute() or path.drive:
            raise ValueError(translate_text('Use a project-relative documentation path.'))
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError(translate_text('The link points outside the project documentation.'))
        position = resolved.relative_to(self.root)
        if position not in README_PAGES and not position.is_relative_to(DOCS_DIRECTORY):
            raise ValueError(translate_text('The link points outside the project documentation.'))
        return resolved

    def read(self, relative: Path | str) -> str:
        path = self.file(relative)
        if path.suffix.lower() != '.md':
            raise ValueError(translate_text('Select a Markdown documentation page.'))
        return path.read_text(encoding='utf-8')

    def index(self) -> dict[Path, str]:
        files = (*README_PAGES, *sorted(
            path.relative_to(self.root) for path in (self.root / DOCS_DIRECTORY).rglob('*.md') if path.is_file()
        ))
        pages = {}
        for path in files:
            if path in README_PAGES and not (self.root / path).is_file():
                continue
            try:
                title = next((line[2:].strip() for line in self.read(path).splitlines() if line.startswith('# ')), '')
            except (OSError, ValueError):
                title = ''
            pages[path] = path.stem if path in README_PAGES else title or path.stem
        return pages
