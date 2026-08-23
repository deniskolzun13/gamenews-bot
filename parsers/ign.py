from parsers.rss_base import RssParser


class IgnParser(RssParser):
    """IGN: международный игровой портал https://www.ign.com/rss/news.xml."""

    name = "ign"
    feed_url = "https://www.ign.com/rss/news.xml"
