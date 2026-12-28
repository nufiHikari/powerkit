"""按发布时刻选取同口径、完整的复盘批次。"""

from bisect import bisect_left
from datetime import date, datetime

from powerkit.timegrid import parse_aware_datetime


class History:
    def __init__(self, datasets, scope, last: date, as_of: datetime):
        self.versions = {}
        for batch in datasets:
            meta = batch["meta"]
            if batch["status"] != "valid" or meta["kind"] != "review_v1":
                continue
            if any(meta[key] != value for key, value in scope.items()):
                continue
            day = date.fromisoformat(meta["delivery_date"])
            published = parse_aware_datetime(meta["available_at"])
            if day <= last and published <= as_of:
                self.versions.setdefault(day, []).append((published, batch["id"]))
        # list_datasets 同时发布时按导入顺序倒排，稳定排序保留此顺序。
        for versions in self.versions.values():
            versions.sort(key=lambda pair: pair[0], reverse=True)
        self.days = sorted(self.versions)

    def latest(self, day, cutoff):
        for published, dataset_id in self.versions.get(day, ()):
            if published <= cutoff:
                return {"delivery_date": day.isoformat(), "dataset_id": dataset_id,
                        "available_at": published.isoformat()}
        return None

    def previous_seven(self, target, cutoff, same_day_type):
        sources = []
        stop = bisect_left(self.days, target)
        for index in range(stop - 1, -1, -1):
            day = self.days[index]
            if same_day_type and (day.weekday() < 5) != (target.weekday() < 5):
                continue
            source = self.latest(day, cutoff)
            if source:
                sources.append(source)
                if len(sources) == 7:
                    break
        return sources
