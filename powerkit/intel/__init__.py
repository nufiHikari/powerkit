"""power-intel：电力情报与规则库子包门面。

统一聚合公开政策/监管文件采集与检索（policy）以及每日市场资讯采集/推送（datasource news）。
不依赖 powerkit.sim；与 powerkit.settle 的通知同步仅通过可选桥接函数按需调用。
"""

from powerkit.datasource.news_identity import article_copy, article_url
from powerkit.datasource.profiles import (
    PROVINCE_PROFILES,
    get_province_profile,
    normalize_news_scope,
    normalize_province,
)
from powerkit.policy.library import compare as compare_policies
from powerkit.policy.library import detail as policy_detail
from powerkit.policy.library import search as search_policies

__all__ = [
    "PROVINCE_PROFILES",
    "article_copy",
    "article_url",
    "compare_policies",
    "get_province_profile",
    "normalize_news_scope",
    "normalize_province",
    "policy_detail",
    "search_policies",
]
