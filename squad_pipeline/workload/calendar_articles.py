"""Separate public league article text from a successful, but empty, page."""
from html.parser import HTMLParser
from urllib.parse import urlsplit

from .sources import article


def league_news(url):
    u = urlsplit(url)
    return u.netloc == 'www.premierleague.com' and u.path.startswith('/en/news/')


class _Body(HTMLParser):
    """Only accept a complete, unambiguous article body. Ignore summary and cards."""
    def __init__(self):
        super().__init__()
        self.parts = []
        self.containers = self.depth = 0
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in ('script', 'style', 'template', 'noscript', 'nav'):
            self.hidden = tag
            return
        if tag != 'div':
            return
        attrs = dict(attrs)
        if ('data-flatplan-body' in attrs or
                'js-article__content' in (attrs.get('class') or '').split()):
            self.containers += 1
            self.depth += 1
        elif self.depth:
            self.depth += 1

    def handle_data(self, data):
        if self.depth and not self.hidden:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if self.hidden:
            if self.hidden == tag:
                self.hidden = None
        elif self.depth and tag == 'div':
            self.depth -= 1


def review_text(url, raw):
    """Return the exact string used for review offsets and the extraction route."""
    if not league_news(url):
        return article(raw), 'PAGE'
    reader = _Body()
    reader.feed(raw)
    reader.close()
    if reader.containers != 1 or reader.depth:
        return '', 'UNVERIFIED_TEMPLATE'
    text = ' '.join(' '.join(reader.parts).split())
    return text, 'ARTICLE_BODY' if text else 'EMPTY_BODY'
