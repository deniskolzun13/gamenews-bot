from parsers.rss_base import RssParser


class PcGamerParser(RssParser):
    """PC Gamer: игровой портал https://www.pcgamer.com/rss/."""

    name = "pcgamer"
    feed_url = "https://www.pcgamer.com/rss/"
