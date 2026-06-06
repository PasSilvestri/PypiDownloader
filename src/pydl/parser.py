from html.parser import HTMLParser
from typing import List, Tuple, Optional, Union

class HTMLIndexParser(HTMLParser):
    """Parses simple index PEP 503 directory HTML files to extract links safely.
    
    Links are stored as (href, text, yanked) tuples where yanked is:
      - None if the release is not yanked
      - A string (the yanked reason) or True if data-yanked is present with no value
    """
    def __init__(self):
        super().__init__()
        self.links: List[Tuple[str, str, Optional[Union[str, bool]]]] = []
        self.current_href: Optional[str] = None
        self.current_yanked: Optional[Union[str, bool]] = None
        self.current_data: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]):
        if tag.lower() == "a":
            attrs_dict = dict(attrs)
            if "href" in attrs_dict:
                self.current_href = attrs_dict["href"]
                self.current_data = []
                # PEP 592: data-yanked attribute indicates a yanked release
                if "data-yanked" in attrs_dict:
                    yanked_val = attrs_dict["data-yanked"]
                    self.current_yanked = yanked_val if yanked_val else True
                else:
                    self.current_yanked = None

    def handle_data(self, data: str):
        if self.current_href is not None:
            self.current_data.append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "a" and self.current_href is not None:
            text = "".join(self.current_data).strip()
            self.links.append((self.current_href, text, self.current_yanked))
            self.current_href = None
            self.current_yanked = None
