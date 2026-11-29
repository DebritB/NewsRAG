"""RSS scrapers for Australian news sources.

Every source shares the same fetch/parse logic in ``RSSScraper``; a source only
declares what is different about it (feeds, source name, default author).
"""
import logging
import os
from datetime import datetime
from typing import List, Optional

import feedparser
from dateutil import parser as date_parser

from models import Article
from .html_extractor import (
    extract_full_content_from_url,
    is_placeholder_text,
    sanitize_text,
    sanitize_text_alnum_only,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _env_flag(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() in ('1', 'true', 'yes')


TRY_FULL_EXTRACTION_IN_PRODUCTION = _env_flag('TRY_FULL_EXTRACTION_IN_PRODUCTION', 'true')
# Only attempt full HTML extraction if the RSS-provided content is short
EXTRACTION_CONTENT_THRESHOLD = 400
# Control whether to use strict alphanumeric-only sanitization in production
USE_STRICT_SANITIZER_IN_PRODUCTION = _env_flag('USE_STRICT_SANITIZER_IN_PRODUCTION', 'false')

_sanitize = sanitize_text_alnum_only if USE_STRICT_SANITIZER_IN_PRODUCTION else sanitize_text


# ---------------------------------------------------------------------------
# Post-processing (independent of any one source)
# ---------------------------------------------------------------------------
def _post_process_article(article: Article) -> Article:
    """Replace short RSS content with the full page text, then sanitize content and summary."""
    try:
        original_len = len(article.content or '')
        extracted_len = 0
        strategy = None

        if TRY_FULL_EXTRACTION_IN_PRODUCTION and article.url:
            if original_len > EXTRACTION_CONTENT_THRESHOLD:
                logger.debug(f"Skipping full extraction for {article.url}: RSS content is long enough")
            else:
                try:
                    full_content, strategy = extract_full_content_from_url(article.url)
                    extracted_len = len(full_content or '')
                    if full_content and not is_placeholder_text(full_content):
                        article.content = full_content
                except Exception as e:
                    logger.debug(f"Full content extraction failed for {article.url}: {e}")

        # Diagnostics read by tests/extract/local_rss_scrapers.py
        article.extraction_strategy = strategy or 'rss'
        article._original_len = original_len
        article._extracted_len = extracted_len

        if isinstance(article.summary, str):
            article.summary = _sanitize(article.summary)
        if isinstance(article.content, str):
            article.content = _sanitize(article.content)
    except Exception as e:
        logger.error(f"Error post-processing article {article.url}: {e}")
    return article


# ---------------------------------------------------------------------------
# Base scraper: all shared fetch/parse logic
# ---------------------------------------------------------------------------
class RSSScraper:
    """Scrapes one news source made of one or more RSS feeds.

    Subclasses set:
        SOURCE          - source name stored on each article
        RSS_FEEDS       - list of (feed name, feed URL)
        DEFAULT_AUTHOR  - author when the entry has none (defaults to SOURCE)
        CATEGORY        - pre-set category, or None to classify later
        MAX_ARTICLES    - default limit for scrape()
    """

    SOURCE: str = ''
    RSS_FEEDS: List[tuple] = []
    DEFAULT_AUTHOR: Optional[str] = None
    CATEGORY: Optional[str] = None
    MAX_ARTICLES: int = 100

    def scrape(self, max_articles: Optional[int] = None) -> List[Article]:
        """Scrape every feed of this source and return up to max_articles articles."""
        limit = self.MAX_ARTICLES if max_articles is None else max_articles
        articles: List[Article] = []

        for feed_name, feed_url in self.RSS_FEEDS:
            logger.info(f"Scraping {feed_name}...")
            feed_articles = self._scrape_feed(feed_url, feed_name)
            articles.extend(feed_articles)
            logger.info(f"Found {len(feed_articles)} articles from {feed_name}")

        return articles[:limit]

    def _scrape_feed(self, feed_url: str, feed_name: str) -> List[Article]:
        """Parse one RSS feed into articles, skipping entries that fail."""
        try:
            feed = feedparser.parse(feed_url)
        except Exception as e:
            logger.error(f"Error fetching {feed_name} feed {feed_url}: {e}")
            return []

        articles = []
        for entry in feed.entries:
            try:
                articles.append(_post_process_article(self._to_article(entry, feed_name)))
            except Exception as e:
                logger.error(f"Error parsing {feed_name} article: {e}")
        return articles

    def _to_article(self, entry, feed_name: str) -> Article:
        source = self._source_for(feed_name)
        return Article(
            title=entry.title,
            url=entry.link,
            source=source,
            published_date=self._parse_date(entry.get('published', '')),
            content=self._extract_content(entry),
            summary=entry.get('summary', ''),
            author=entry.get('author', self.DEFAULT_AUTHOR or source),
            category=self.CATEGORY,
            keywords=[],
            image_url=self._extract_image(entry),
        )

    def _source_for(self, feed_name: str) -> str:
        """Source name for articles from this feed (overridable for multi-outlet scrapers)."""
        return self.SOURCE

    @staticmethod
    def _parse_date(date_str: str) -> datetime:
        try:
            return date_parser.parse(date_str)
        except (ValueError, OverflowError, TypeError):
            return datetime.now()

    @staticmethod
    def _extract_content(entry) -> str:
        if hasattr(entry, 'content'):
            return entry.content[0].value
        if hasattr(entry, 'summary'):
            return entry.summary
        return ''

    @staticmethod
    def _extract_image(entry) -> str:
        if hasattr(entry, 'media_content'):
            return entry.media_content[0].get('url', '')
        for link in getattr(entry, 'links', []):
            if link.get('type', '').startswith('image/'):
                return link.get('href', '')
        return ''


# ---------------------------------------------------------------------------
# Sources: configuration only
# ---------------------------------------------------------------------------
class ABCNewsScraper(RSSScraper):
    """ABC News Australia - all news"""
    SOURCE = 'ABC News'
    RSS_FEEDS = [
        ('ABC News - Just In', 'https://www.abc.net.au/news/feed/51120/rss.xml'),
        ('ABC News - Top Stories', 'https://www.abc.net.au/news/feed/45910/rss.xml'),
    ]


class GuardianAUScraper(RSSScraper):
    """The Guardian Australia - all news"""
    SOURCE = 'The Guardian Australia'
    DEFAULT_AUTHOR = 'The Guardian'
    MAX_ARTICLES = 150
    RSS_FEEDS = [
        ('The Guardian AU - All', 'https://www.theguardian.com/au/rss'),
        ('The Guardian AU - Australia News', 'https://www.theguardian.com/australia-news/rss'),
    ]


class NewsDotComAUScraper(RSSScraper):
    """News.com.au - national + travel"""
    SOURCE = 'News.com.au'
    MAX_ARTICLES = 60
    RSS_FEEDS = [
        ('News.com.au - Breaking News', 'https://www.news.com.au/content-feeds/latest-news-national/'),
        ('News.com.au - Travel', 'https://www.news.com.au/content-feeds/latest-news-travel/'),
    ]


class SMHScraper(RSSScraper):
    """Sydney Morning Herald - all news"""
    SOURCE = 'Sydney Morning Herald'
    DEFAULT_AUTHOR = 'SMH'
    MAX_ARTICLES = 40
    RSS_FEEDS = [
        ('SMH - Latest News', 'https://www.smh.com.au/rss/feed.xml'),
        ('SMH - National', 'https://www.smh.com.au/rss/national.xml'),
    ]


class TheAgeScraper(RSSScraper):
    """The Age - all news"""
    SOURCE = 'The Age'
    MAX_ARTICLES = 40
    RSS_FEEDS = [
        ('The Age - Latest', 'https://www.theage.com.au/rss/feed.xml'),
        ('The Age - National', 'https://www.theage.com.au/rss/national.xml'),
    ]


class SBSNewsScraper(RSSScraper):
    """SBS News"""
    SOURCE = 'SBS News'
    MAX_ARTICLES = 30
    RSS_FEEDS = [('SBS News - Latest', 'https://www.sbs.com.au/news/feed')]


class NineNewsScraper(RSSScraper):
    """9News"""
    SOURCE = '9News'
    MAX_ARTICLES = 20
    RSS_FEEDS = [('9News - National', 'https://www.9news.com.au/rss')]


class SevenNewsScraper(RSSScraper):
    """7News"""
    SOURCE = '7News'
    RSS_FEEDS = [('7News - Latest', 'https://7news.com.au/feed')]


class BrisbaneTimesScraper(RSSScraper):
    """Brisbane Times"""
    SOURCE = 'Brisbane Times'
    MAX_ARTICLES = 20
    RSS_FEEDS = [('Brisbane Times - Latest', 'https://www.brisbanetimes.com.au/rss/feed.xml')]


class WATodayScraper(RSSScraper):
    """WA Today"""
    SOURCE = 'WA Today'
    MAX_ARTICLES = 20
    RSS_FEEDS = [('WA Today - Latest', 'https://www.watoday.com.au/rss/feed.xml')]


class CanberraTimesScraper(RSSScraper):
    """Canberra Times"""
    SOURCE = 'Canberra Times'
    MAX_ARTICLES = 20
    RSS_FEEDS = [('Canberra Times - Latest', 'https://www.canberratimes.com.au/rss.xml')]


class AustralianSportsScraper(RSSScraper):
    """Several sports outlets; each feed is its own source, all pre-categorised as Sports."""
    CATEGORY = 'Sports'
    RSS_FEEDS = [
        ('AFL - Latest', 'https://www.afl.com.au/rss'),
        ('NRL - Latest', 'https://www.nrl.com.au/rss'),
        ('Cricket Australia - Latest', 'https://www.cricket.com.au/rss'),
        ('Fox Sports Australia - Latest', 'https://www.foxsports.com.au/rss'),
    ]

    def _source_for(self, feed_name: str) -> str:
        return feed_name.split(' - ')[0]  # e.g. 'AFL'
