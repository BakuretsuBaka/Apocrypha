# -*- coding: utf-8 -*-
#  This file is part of Apocrypha, a fork of Calibre-Web.
#  Licensed under the GNU General Public License v3 or later.

# Open Library search API: https://openlibrary.org/dev/docs/api/search
import requests

from cps import logger
from cps.isoLanguages import get_language_name
from cps.services.Metadata import MetaRecord, MetaSourceInfo, Metadata

log = logger.create()


class OpenLibrary(Metadata):
    __name__ = "Open Library"
    __id__ = "openlibrary"
    DESCRIPTION = "Open Library"
    META_URL = "https://openlibrary.org/"
    SEARCH_URL = "https://openlibrary.org/search.json"
    FIELDS = "key,title,author_name,cover_i,first_publish_year,publisher,isbn,language,subject"

    def search(self, query, generic_cover="", locale="en"):
        if not self.active:
            return []
        try:
            response = requests.get(self.SEARCH_URL, timeout=(5, 20),
                                    params={"q": query, "limit": 10, "fields": self.FIELDS},
                                    headers={"User-Agent": "Apocrypha/0.1"})
            response.raise_for_status()
            docs = response.json().get("docs", [])
        except (requests.RequestException, ValueError) as e:
            log.warning(e)
            return None
        return [self._parse(doc, generic_cover, locale) for doc in docs if doc.get("title")]

    def _parse(self, doc, generic_cover, locale):
        work = doc.get("key", "").rsplit("/", 1)[-1]
        match = MetaRecord(
            id=work,
            title=doc["title"],
            authors=doc.get("author_name", []),
            url=self.META_URL + "works/" + work,
            source=MetaSourceInfo(id=self.__id__, description=self.DESCRIPTION, link=self.META_URL),
        )
        cover = doc.get("cover_i")
        match.cover = "https://covers.openlibrary.org/b/id/{}-L.jpg".format(cover) if cover else generic_cover
        match.description = ""
        match.publisher = (doc.get("publisher") or [""])[0]
        year = doc.get("first_publish_year")
        match.publishedDate = "{:04d}-01-01".format(year) if year else ""
        match.series, match.series_index = "", 1
        match.rating = 0
        match.tags = doc.get("subject", [])[:8]
        languages = (get_language_name(locale, code) for code in doc.get("language", [])[:3])
        match.languages = [name for name in languages if name and name != "Unknown"]
        match.identifiers = {"openlibrary": work}
        isbns = [i for i in doc.get("isbn", []) if len(i) == 13]
        if isbns:
            match.identifiers["isbn"] = isbns[0]
        return match
