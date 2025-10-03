import re

from scrapy.crawler import CrawlerProcess
from scrapy.settings import Settings
from scrapy.selector import Selector
from scrapy.http import Request, FormRequest
import json
from pathlib import Path
import scrapy
import random
import pandas as pd
from lxml.html.clean import Cleaner
from lxml.html.defs import safe_attrs
from lxml import etree
import requests
import shutil
import gzip
import ast
from collections import defaultdict as ddict


class ArticlesPipeline(object):

    def open_spider(self, spider):
        self.file = open(Path(__file__).parent / spider.data_folder / f"{spider.name}.jl", 'a+', encoding="utf-8")

    def close_spider(self, spider):
        self.file.close()

    def process_item(self, item, spider):
        line = json.dumps(item, ensure_ascii=False) + "\n"
        self.file.write(line)
        return item


class MightySpider(scrapy.Spider):

    def __init__(self, name=None, test_urls=None, data_folder='data', domain='.lt', join=False,
                 sitemap_xpath='//loc/text()', articles_xpath='//loc/text()', auto_update=True,
                 **kwargs):
        self.name, self.test_urls, self.data_folder, self.auto_update = name, test_urls, data_folder, auto_update
        data_folder = Path(__file__).parent / self.data_folder
        data_folder.mkdir(parents=True, exist_ok=True)
        (Path(__file__).parent / "sitemaps").mkdir(parents=True, exist_ok=True)

        self.sitemap_xpath, self.articles_xpath = sitemap_xpath, articles_xpath
        self.domain = domain
        self.join = join

        data_file_path = data_folder / f"{self.name}.jl"
        if data_file_path.exists():
            df = pd.read_json(str(data_file_path), encoding="utf-8", orient='records', lines=True)
            # if 'sitemap' not in df:
            #     df['sitemap'] = 'sitemap'
            # if 'sitemap' not in df:
            #     df['sitemap'] = 'sitemap'
            self.existing_urls = ddict(set, df.groupby('sitemap')['url'].apply(set).to_dict()) if (len(df) > 0) else ddict(set)
        else:
            self.existing_urls = ddict(set)

        self.replacements = [("<br>", "X00XbrX99X"), ("<i>", "X00XiX99X"), ("</i>", "X00XigX99X"),
                             ("<u>", "X00XuX99X"), ("</u>", "X00XugX99X"),
                             ("<strong>", "X00XstrongX99X"),
                             #                              ("<ol>", "X00XolX99X"), ("</ol>", "X00XolgX99X"),
                             #                              ("<li>",  "X00XliX99X"), ("</li>",  "X00XligX99X"),
                             #  ("<blockquote>", "X00XblockquoteX99X"), ("</blockquote>", "X00XblockquotegX99X"),
                             ("<em>", "X00XemX99X"), ("</em>", "X00XemgX99X"), ("</strong>", "X00XstronggX99X")]
        super().__init__(name=name, **kwargs)

    def test_start_requests(self):
        for test_url in self.test_urls:
            yield scrapy.Request(test_url, callback=self.parse_article, dont_filter=True,
                                 cb_kwargs={'url': test_url.split(f"{self.name}{self.domain}/")[1],
                                            'sitemap': 'sitemap'})
        yield from super().start_requests()

    def article_part_is_good(self, part):
        ends = [".jpg", '.png', '.jpeg', '.gif']
        return not any([part.endswith(end) for end in ends])

    def sitemap_is_good(self, sitemap):
        return True

    def parse(self, response):
        response.selector.remove_namespaces()
        sitemaps = response.xpath(self.sitemap_xpath).extract()
        for sitemap in sitemaps[::-1]:
            if not self.sitemap_is_good(sitemap):
                continue
            if self.join:
                sitemap = response.urljoin(sitemap)
            yield scrapy.Request(sitemap, callback=self.parse_sitemap,
                                 cb_kwargs={'sitemap': sitemap.split(f"{self.name}{self.domain}/")[1]})

    def parse_sitemap(self, response, sitemap):
        response.selector.remove_namespaces()
        skipped = 0
        articles = response.xpath(self.articles_xpath).extract()

        for article in articles:
            if self.join:
                article = response.urljoin(article)
            part = article.split(f"{self.name}{self.domain}/")
            if not bool(part):
                continue
            if len(part) == 1:
                continue
            part = part[1]

            if not self.article_part_is_good(part):
                continue

            if part in self.existing_urls[sitemap]:
                skipped += 1
                continue
            yield scrapy.Request(article, callback=self.parse_article,
                                 meta={'page': response.meta['page']} if 'page' in response.meta else None,
                                 cb_kwargs={"url": part, 'sitemap': sitemap})
            self.existing_urls[sitemap].add(part)
        if skipped > 0:
            self.logger.info(f"skipped {skipped} articles")

    def parse_article(self, response, url, sitemap):
        results = {
            'scraping_time': pd.Timestamp.now().strftime('%Y-%m-%d %X'),
            "lang": response.xpath("/html/@lang").get(), 'sitemap': sitemap, 'url': url,
            "date": response.xpath('head/meta[@property="article:published_time"]/@content').get(),
            "keywords": response.xpath('head/meta[@name="keywords"]/@content').get(),
            "tags": response.xpath('head/meta[@property="article:tag"]/@content').getall(),
            "section": response.xpath('head/meta[@property="article:section"]/@content').get()
        }
        for i in ['title', 'type', 'site_name', 'description', 'author']:
            results[i] = response.xpath(f'head/meta[@property="og:{i}"]/@content').get()
        yield results

    def replace_br_i_em(self, response):
        """ xpath should point to a single big node containing everything"""
        # text = response.xpath(xpath).get()
        # need to add main
        attrs = frozenset(list(safe_attrs) + ['itemprop', 'data-elementor-type', 'data-type'])
        text = Cleaner(kill_tags=['figure'], safe_attrs=attrs).clean_html(response.text)
        if text is None:
            return None
        for pat, repl in self.replacements:
            text = text.replace(pat, repl)
        if self.name in ['15min', 'kaunozinios', 'kasvyksta', 'vlkk']:  # ~delfi, lrt
            text = text.replace("<li>", "<li>\t● ")  # ● •
        # todo: could we here drop something more?
        # return modified response

        return Selector(text=text)

    def restore_br_i_em(self, text):
        for pat, repl in self.replacements:
            if pat == "<br>":
                pat = "\n"
            text = text.replace(repl, pat)
        return text

    @staticmethod
    def paragraph_from_pieces(list_of_gets):
        if len(list_of_gets) > 0:
            rst = "".join(list_of_gets)  # merge lists to a single sequence
            rst = " ".join(rst.split())  # normalize all spaces
            return rst

    def extract_paragraphs(self, response_, p_selection_node):
        response = self.replace_br_i_em(response_)
        if response is None:
            return
        paragraphs = []
        for p in response.xpath(p_selection_node):
            pieces = p.xpath('descendant-or-self::text()').getall()
            pieces = self.paragraph_from_pieces(pieces)
            if pieces is not None:
                paragraphs.append(pieces)
        main_text = "\n".join(paragraphs).strip()
        main_text = self.restore_br_i_em(main_text)
        return main_text


class DelfiSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ["https://www.delfi.lt/sitemap.xml"]
        super().__init__(name='delfi', **kwargs)
    
    def article_part_is_good(self, part):
        starts = ['video', 'temos/', 'images/']
        return super().article_part_is_good(part) and not any([part.startswith(start) for start in starts])
        
    def parse_article(self, response, url, sitemap):
        rezults = list(super().parse_article(response, url, sitemap))[0]

        for k in ["articleid", "publishtime", "category", "source", "categoryname", "eks-comcount"]:
            rezults[k] = response.xpath(f'head/meta[@name="cXenseParse:recs:{k}"]/@content').get()

        rst = response.xpath('//text()[ancestor-or-self::div[@class="delfi-article-lead"]]').getall()
        rezults["description2"] = self.paragraph_from_pieces(rst)

        d3 = '//div[@class="article-body"]/div[@class="row"]/div[@class="col-xs-8"]/div[1]/text()'
        rst = response.xpath(d3).getall()
        rezults["description3"] = self.paragraph_from_pieces(rst)

        exclude = 'not(ancestor::div[@class="related-articles bb2"]) and not(ancestor::div[@class="a-social-buttons"])'
        exclude += ' and not(ancestor::div[@class="mb20 bb2"]) and not(ancestor::div[@id="appComments"])'
        exclude += ' and not(child::iframe) and not(child::script) and not(ancestor::div[@class="dgs-async-container"])'
        exclude += ' and not(ancestor::div[@class="dgslt-sidebar-right"])'
        exclude += ' and not(ancestor::blockquote[@class="twitter-tweet"])'
        exclude += ' and not(ancestor::div[@class="article-comments"])'
        exclude += ' and not(ancestor::div[@class="article-latest"])'

        some_text_cond = f'not(@class) and not(@id) and not(@style) and ancestor::div[@class="col-xs-8"] and {exclude}'
        rst = response.xpath(f'//div[{some_text_cond}]/text()').getall()
        rezults["some_text"] = self.paragraph_from_pieces(rst)

        paragraphs = []

        if rezults["url"].startswith("apps/"):
            ancestor = '@class="content-wrapper"'
        elif (rezults["source"] is not None) and (rezults["source"] == "M360"):
            ancestor = '@class="article-body-inner"'
        elif rezults["url"].startswith("multimedija/"):
            ancestor = '@class="col-xs-12 col-sm-8 col-md-5 m-auto"'
        elif rezults["url"].startswith("receptai/"):
            ancestor = '@class="article-body recipe-body"'
        else:
            ancestor = '@class="col-xs-8"'
        if not rezults["url"].startswith("plius/"):

            response = self.replace_br_i_em(response)
            if response is None:
                self.logger.info(f"bad scraping {rezults['url']} article")
                return

            aaa = " | ".join([f'body//{j}[ancestor::div[{ancestor}] and {exclude}]' for j in ["p", "h2"]])
            for p in response.xpath(aaa):
                rst = p.xpath('descendant-or-self::text()').getall()
                rst = self.paragraph_from_pieces(rst)
                if rst is not None:
                    paragraphs.append(rst)

            rezults["main"] = "\n".join(paragraphs).strip()
            rezults["main"] = self.restore_br_i_em(rezults["main"])

        yield rezults


class SputnikSpider(MightySpider):
    def __init__(self, **kwargs):
        self.start_urls = ["https://sputniknews.lt/sitemap_article_index.xml"]
        super().__init__(name="sputniknews", **kwargs)
        self.replacements.extend([("<blockquote", "<p"), ("</blockquote", "</p")])

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = '//div[@class="article__announce-text"]'
        results["description2"] = self.extract_paragraphs(response, p_selection_node)

        ancestor = ' and ancestor::div[@class="article__body"]'
        p_selection_node = f'//div[@data-type="quote" or @data-type="text" or @data-type="h3"{ancestor}]'
        results["main"] = self.extract_paragraphs(response, p_selection_node)

        # '//div[@data-type="quote" or @data-type="text" or @data-type="h3"]'
        # p_selection_node = '//div[@class="article__text"]'
        # results["some_text"] = self.extract_paragraphs(response, p_selection_node)

        results["author"] = response.xpath('head/meta[@property="article:author"]/@content').get()
        yield results


class EkspertaiSpider(MightySpider):

    def __init__(self, **kwargs):
        super().__init__(name='ekspertai', domain='.eu', join=True, auto_update=False,
                         articles_xpath='//a[ancestor::div[@class="rubrika_desc"]]/@href',
                         **kwargs)

    def start_requests(self):
        self.logger.info(f"we already have {len(self.existing_urls)} articles")
        lst = [("uzsienis", 566), ("trumpai", 532), ("antimafija", 118), ("politika", 854),
               ("kultura", 108), ("laiskai", 15), ("video", 355), ("xxx", 61)]
        for cat, n in lst:
            for i in range(1, n + 1):
                url = f"https://www.ekspertai.eu/{cat}/{i}?"
                yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
                                     cb_kwargs={"sitemap": cat}, meta={'page': i})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['page'] = response.meta['page']
        cond = 'and ancestor::tr and ancestor::div[@class="spec_post"]'

        p_selection_node = '//p[ancestor::div[@class="post_content specific_post"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        results["title"] = response.xpath('//h1[ancestor::div[@class="spec_post"]]/text()').get()
        results["date"] = response.xpath(f'//td[text()[contains(.,"Paskelbta: ")] {cond}]/text()').get()
        results["author"] = response.xpath(f'//td[text()[contains(.,"Autorius: ")] {cond}]/text()').get()
        yield results


class BukimevieningiSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ["https://bukimevieningi.lt/sitemap-index-1.xml"]
        super().__init__(name='bukimevieningi', **kwargs)

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = '//p[ancestor::div[@class="post-content"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["title"] = response.xpath('//h1[@class="post-title"]/text()').get()
        results["author"] = response.xpath('//span[@class="post-meta-author"]/a/text()').get()
        results["cat"] = response.xpath('//p[@class="post-categories"]/a/text()').getall()
        yield results


class KonstantaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.konstanta.lt/sitemap.xml']
        super().__init__(name='konstanta', **kwargs)

    def article_part_is_good(self, part):
        texts = ["wp-content/uploads/", "legacy/media"]
        return super().article_part_is_good(part) and not any([text in part for text in texts])

    def sitemap_is_good(self, sitemap):
        return "post-sitemap" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = '//p[ancestor::div[@class="entry-content clearfix"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["author"] = response.xpath('//span[@class="meta-author"]/span/a/text()').get()

        yield results

class VeSpider(MightySpider):

    def __init__(self,  **kwargs):
        self.start_urls = ['https://ve.lt/sitemap.xml']
        super().__init__(name='ve', **kwargs)

    def article_part_is_good(self, part):
        starts = ['zymos/', 'naujienos/']
        return super().article_part_is_good(part) and any([part.startswith(start) for start in starts])

    def sitemap_is_good(self, sitemap):
        return True

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = '//p[ancestor::div[@class="layout__region layout__region--content-first"]]'
        results['description2'] = self.extract_paragraphs(response, p_selection_node)

        node = 'div[@class="layout__region layout__region--content-second"]'
        contains = ' and not(ancestor::div[contains(@class, "siuo-metu-skaitomiausi")])'
        p_selection_node = f'//p[ancestor::{node} {contains}]'
        p_selection_node += f' | //h2[ancestor::{node}  {contains}]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        results["author"] = response.xpath('//text()[ancestor::span[contains(@class, "autorius")]]').getall(),
        results["cat"] = response.xpath('//text()[ancestor::div[contains(@class, "kategorija")]]').get(),
        results['source'] = response.xpath('//text()[ancestor::span[contains(@class, "saltinis")]]').getall(),
        yield results

class VaikystesSodasSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.vaikystes-sodas.lt/sitemap.xml']
        super().__init__(name="vaikystes-sodas", **kwargs)

    def sitemap_is_good(self, sitemap):
        return "mokyklos.module" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@class="event-content news-inner"]]'
        results["main"] = self.extract_paragraphs(response, p_selection_node)
        yield results


class VaikamsSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.vaikams.lt/sitemap.xml']
        super().__init__(name="vaikams", **kwargs)

    def article_part_is_good(self, part):
        cats = ["sakmes", "pasakos", "padavimai", "eilerasciai", "lopsines"]
        return any([cat == part.split("/")[0] for cat in cats]) and part.endswith("html")

    def parse(self, response):
        yield from self.parse_sitemap(response, "sitemap")

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[contains(@class, "data_content")]]'
        results["main"] = self.extract_paragraphs(response, p_selection_node)
        results['title'] = response.xpath('//h1[@itemprop="name"]/text()').get()
        yield results

class RegionuNaujienosSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.regionunaujienos.lt/sitemap_index.xml']
        super().__init__(name="regionunaujienos", **kwargs)

    def article_part_is_good(self, part):
        texts = ["wp-content/uploads/", "legacy/media", "attach_to_post"]
        return super().article_part_is_good(part) and not any([text in part for text in texts])

    def sitemap_is_good(self, sitemap):
        return "post-sitemap" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        filter_ = ' and not(ancestor::div[contains(@class,"post-style-2")])'
        p_selection_node = f'//p[ancestor::div[@class="turinys clearfix"] {filter_}]'
        results["main"] = self.extract_paragraphs(response, p_selection_node)
        yield results


class ManoteisesSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://manoteises.lt/sitemap_index.xml']
        super().__init__(name="manoteises", **kwargs)

    def sitemap_is_good(self, sitemap):
        allowed = ["organizacija", "institucija", "peticija", "straipsnis", "enciklopedija"]
        return any([a in sitemap for a in allowed])

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = '//p[ancestor::div[@id="content"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["author"] = response.xpath('//text()[ancestor::span[@class="author"]]').get()
        if not bool(results['date']):
            results['date'] = response.xpath('//text()[ancestor::span[@class="date"]]').get()
        yield results


class LiteraturaIrMenasSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://literaturairmenas.lt/sitemap.xml']
        super().__init__(name="literaturairmenas", **kwargs)

    def article_part_is_good(self, part):
        return super().article_part_is_good(part) and ("/" in part)

    def parse(self, response):
        yield from self.parse_sitemap(response, 'sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = '//p[ancestor::div[@class="card-text article-content"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        if not bool(results['date']):
            results['date'] = response.xpath('//div[@class="article-date"]/a/i/text()').get()
        yield results


class NulisSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://nulis.lt/sitemap.xml']
        super().__init__(name="nulis", **kwargs)

    def article_part_is_good(self, part):
        return super().article_part_is_good(part) and (".html" in part)

    def parse(self, response):
        yield from self.parse_sitemap(response, 'sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        date_xpath = '//li[@class="entry__meta-date" and ancestor::article[@class="entry"]]/text()[2]'
        p_selection_node = '//p[ancestor::div[@class="entry__article"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["title"] = response.xpath('/html/head/title/text()').get()
        results['date'] = response.xpath(date_xpath).get().strip()

        yield results


class RuviSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://ruvi.lt/sitemap.xml']
        super().__init__(name="ruvi", **kwargs)

    def article_part_is_good(self, part):
        return super().article_part_is_good(part) and bool(re.search(r'\d+/\d+/\d+', part))

    def parse(self, response):
        yield from self.parse_sitemap(response, 'sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@class="entry-content"] and not(ancestor::div[@id="jp-post-flair"])]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class AntologijaSpider(MightySpider):
    def __init__(self, **kwargs):
        self.start_urls = ['http://antologija.lt/sitemap.xml']
        super().__init__(name="antologija", **kwargs)

    def article_part_is_good(self, part):
        return super().article_part_is_good(part) and ("text/" in part)

    def parse(self, response):
        yield from self.parse_sitemap(response, 'sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        skyrius = " ".join(response.xpath(
            '//div[@id="main"]/div[@class="mr10"]/b//text() | //div[@id="main"]/div[@class="mr10"]/i//text()').getall())
        p_selection_node = '//p[ancestor::div[@class="mr10"]] | //pre[ancestor::div[@class="mr10"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        if len(skyrius) > 0:
            results['main'] = skyrius + "\n\n" + results['main']
        results["title"] = response.xpath('//div[@class="main-title"]/h1/text()').get()
        yield results


class AlkasSpider(MightySpider):

    def __init__(self, **kwargs):
        super().__init__(name="alkas", articles_xpath='//h3/a/@href', auto_update=False, **kwargs)

    def start_requests(self):
        for page in range(1, 1617+1):
            # galima tikrinti, ar jau tokio page turime 30
            url = f"http://alkas.lt/category/visi/page/{page}/"
            yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
                                 cb_kwargs={'sitemap': 'sitemap'}, meta={'page': page})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['page'] = response.meta['page']
        p_selection_node = '//p[ancestor::div[@class="content-inner"] and not(ancestor::div[contains(@class, "yarpp")])]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["author"] = response.xpath('head/meta[@property="article:author"]/@content').get()
        yield results


class SaltiniaiSpider(MightySpider):

    def __init__(self,
                 articles_xpath='//div[@class="search-results"]/ul/li/span/a/@href',
                 sitemap_xpath='//div[@class="top-menu-dictionary"]/a/@href', **kwargs):
        self.start_urls = ['http://www.xn--altiniai-4wb.info/']
        super().__init__(name="xn--altiniai-4wb", domain='.info', join=True,
                         articles_xpath=articles_xpath, sitemap_xpath=sitemap_xpath, **kwargs)

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        p_selection_node = f'//span[ancestor::div[@class="article-details"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results['cat'] = response.xpath('//div[@class="article-details"]/div[@class="article-breadcrumbs"]/text()').get()
        results['title'] = response.xpath('//div[@class="article-details"]/h1/text()').get()
        yield results


class SatenaiSpider(MightySpider):

    def __init__(self, **kwargs):
        target_folder = Path(__file__).parent / 'sitemaps'
        target_folder.mkdir(parents=True, exist_ok=True)
        sitemap_file = target_folder / 'satenai_sitemap.xml'
        if not sitemap_file.exists():
            self.download_sitemap(target_folder)
        self.start_urls = [sitemap_file.absolute().as_uri()]
        super().__init__(name="satenai", auto_update=False, **kwargs)

    @staticmethod
    def download_sitemap(target_folder):
        with requests.get("http://www.satenai.lt/sitemap.xml.gz", stream=True) as r:
            with open(str(target_folder / "satenai_sitemap.xml.gz"), 'wb') as f:
                shutil.copyfileobj(r.raw, f)
        with gzip.open(str(target_folder / 'satenai_sitemap.xml.gz'), 'rb') as f_in:
            with open(str(target_folder / 'satenai_sitemap.xml'), 'wb') as f_out:
                shutil.copyfileobj(f_in, f_out)
        (target_folder / 'satenai_sitemap.xml.gz').unlink()

    def article_part_is_good(self, part):
        # returns True if we have to drop the part, False to scrape
        return super().article_part_is_good(part) and not part.startswith('pdf-archyvas/')

    def parse(self, response):
        yield from self.parse_sitemap(response, sitemap='sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        filter_ = ' and not(@class="wp-caption-text")'
        p_selection_node = f'//p[ancestor::div[@class="summary"]{filter_}]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        results["author"] = response.xpath('//div[@class="author"]/text()').get()
        results["title"] = response.xpath(f'head/title/text()').get()
        results["date"] = response.xpath(f'//time[@class="published"]/@datetime').get()
        yield results


class BiblijaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://biblija.lt/index.aspx?cmp=toc']
        super().__init__(name="biblija", join=True, auto_update=False,
                         articles_xpath='//a[ancestor::table[@width="98%"] and not(contains(text(), "Įvadas"))]/@href',
                         **kwargs)

    def parse(self, response):
        yield from self.parse_sitemap(response, sitemap='sitemap')
        response.selector.remove_namespaces()

    @staticmethod
    def get_biblija_main(response):
        xpath = '//tr[ancestor::table[ancestor::span[@id="ctl00_ContentLB"] and not(@class="skaitymas_nav_table") ]]'
        text = []
        for row in response.xpath(xpath):
            for col in row.xpath("td"):
                # try getting p
                paragraphs = col.xpath("p")
                if len(paragraphs) > 0:
                    main = []
                    for par in paragraphs:
                        list_of_text = par.xpath("descendant-or-self::text()").extract()
                        main.append("".join(list_of_text))
                    text.append("\n".join(main))
                else:
                    text.append("".join(col.xpath("descendant-or-self::text()").extract()))
        if len(text) > 0:
            rez = "\n".join(text)
            rez = rez.replace("\xa0", "")
            rez = rez.replace("\n\n\n", "\n\n")
            return rez

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results["main"] = self.get_biblija_main(response)
        yield results


class BernardinaiSpider(MightySpider):
    def __init__(self, **kwargs):
        self.start_urls = ['https://www.bernardinai.lt/sitemap_index.xml']
        super().__init__(name="bernardinai", **kwargs)

    def article_part_is_good(self, part):
        texts = ["wp-content/uploads/", "legacy/media"]
        return super().article_part_is_good(part) and not any([text in part for text in texts])

    def sitemap_is_good(self, sitemap):
        return "post-sitemap" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        # description2
        p_selection_node = '//p[ancestor::div[@class="intro-text"]]'
        results['description'] = self.extract_paragraphs(response, p_selection_node)

        exclude = 'ancestor::div[@class="list-newsletter-wrap"]'
        exclude2 = 'ancestor::div[@class="related-articles related-articles--foot-pl"]'
        exclude3 = 'ancestor::div[@class="intro-text"]'
        exclude4 = 'ancestor::blockquote'
        ancestor = 'ancestor::div[@class="full-content full-content--width-68"]'
        p_selection_node = f'//p[{ancestor} and not({exclude}) and not({exclude2}) and not({exclude3}) and not({exclude4})]'

        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["author"] = response.xpath('//p[@class="author top__item"]/a/text()').get()
        yield results


class KasVykstaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://kaunas.kasvyksta.lt/sitemap-index-1.xml']
        super().__init__(name="kasvyksta", **kwargs)

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        # there is a problem: it also includes outside main
        # and you can not just take inner html from scrapy selector...
        # main is removed by cleaner...
        filter_ = ' and not(ancestor::div[@data-elementor-type="footer"])'
        p_selection_node = f'//p[ancestor::div[@class="elementor-widget-container"]{filter_}]'
        p_selection_node += f' | //div[@class="elementor-widget-container"]/ul[ancestor::div[@class="elementor-widget-container"]{filter_}]/li'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results["author"] = response.xpath('//span[@class="author"]//text()').getall()
        results["date"] = response.xpath('//span[@class="date"]/text()').get()
        yield results


class VLESpider(MightySpider):

    def __init__(self, **kwargs):
        super().__init__(name="vle", auto_update=False, **kwargs)

    def start_requests(self):
        # "https://www.vle.lt/straipsnis/lietuvos-didzioji-kunigaikstyste/"
        articles = pd.read_pickle(Path(__file__).parent / 'sitemaps' / "VLE_sitemap.gz")['url'].tolist()
        skipped = 0
        for article in articles[::-1]:
            part = article.split(f"{self.name}{self.domain}/")[1]
            if part in self.existing_urls['sitemap']:
                skipped += 1
                continue
            yield scrapy.Request(article, callback=self.parse_article, cb_kwargs={"url": part, "sitemap": 'sitemap'})
            self.existing_urls['sitemap'].add(part)
        self.logger.info(f"skipped {skipped} articles")

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        ancestor = 'ancestor::div[@class="content-before-ajax"]'
        p_selection_node = f'//p[{ancestor} and not(@class="pav") and not(@class="aut")] | //h3[{ancestor}]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        results["apibr"] = self.extract_paragraphs(response, f'//span[@class="apibr" and {ancestor}]')
        results["author"] = response.xpath('//p[@class="aut"]/text()').getall()
        yield results


class My15minSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.15min.lt/static/sitemaps/articles_index.xml']
        super().__init__(name="15min", **kwargs)

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        for ii in ["author", "news_keywords"]:
            results[ii] = response.xpath(f'head/meta[@name="{ii}"]/@content').get()

        # description
        desc_add_cond = 'ancestor::div[@class="video_meta"]'
        ff = '@itemprop="description"'
        p_selection_node = f'//h4[{ff}] | //p[{ff} and {desc_add_cond}] | //div[@class="intro"]'
        results['description2'] = self.extract_paragraphs(response, p_selection_node)

        # main
        ancestor = 'ancestor::div[@class="text"] and ancestor::div[@class="article-content"]'
        exclude = ' and not(ancestor::div[@class="subscription-callout-holder"])'
        p_selection_node = f'//p[{ancestor}{exclude}] | //h2[{ancestor}{exclude}] | //div[@class="text"]/ul[{ancestor}{exclude}]/li'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        backup_text = None
        if not bool(results['main']):
            hrefs = response.xpath(f'//a[{ancestor}{exclude}]').extract()
            if len(hrefs) == 0:
                exclude = f'{exclude} and not(@class="subscription-callout-holder")'
                p_selection_node = f'//div[@class="text" {exclude}] | //div[@class="article-content" {exclude}] '
                backup_text = self.extract_paragraphs(response, p_selection_node)
        context = response.xpath('head/script[@type="application/ld+json" and contains(text(), "publish")]/text()').get()
        if context is not None:
            for k, v in {':false': ':False', ':true': ':True', ':null': ':None'}.items():
                context = context.replace(k, v)
            context = ast.literal_eval(context)
        else:
            context = {}

        results["description"] = context.get("description")
        results["date"] = context.get("datePublished")
        results["backup_text"] = backup_text
        yield results


class KaunoDienaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = [f'http://kauno.diena.lt/sitemap/kd/sitemap{i}.xml' for i in range(1, 10)]
        super().__init__(name="kauno.diena", auto_update=False, **kwargs)

    def parse(self, response):
        yield from self.parse_sitemap(response, 'sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        if (results['title'] is None) or (not len(results["title"]) > 0):
            results["title"] = response.xpath(f'head/meta[@property="dc:title"]/@content').get()

        results["date"] = response.xpath('//time[@itemprop="datePublished"]/@datetime').get()
        if (results["date"] is not None) and (not (len(results["date"]) > 0)):
            results["date"] = response.xpath('//div[@class="article-date"]/text()').get()

        authors = response.xpath('//span[@class="article-source"]/descendant-or-self::text()').getall()
        results["article-source"] = " ".join("".join(authors).split()) if len(authors) > 0 else None

        only_this_article_cond = 'ancestor::div[@class="straipsnio-teksto-wrapper"]'
        p_selection_node = f'//p[ancestor::span[@class="article-intro"] and {only_this_article_cond}]'
        results["description2"] = self.extract_paragraphs(response, p_selection_node)

        exclude = "and not(ancestor::blockquote)"
        p_selection_node = f'//p[ancestor::span[@itemprop="articleBody"] and {only_this_article_cond} {exclude}]'
        results["main"] = self.extract_paragraphs(response, p_selection_node)

        p_selection_node = f'//div[ancestor::span[@itemprop="articleBody"] and {only_this_article_cond} {exclude}] | {p_selection_node}'
        results['some_text'] = self.extract_paragraphs(response, p_selection_node)

        results["description"] = response.xpath(f'head/meta[@name="description"]/@content').get()

        if results['main'] == results['some_text']:
            results['some_text'] = None
            # some_text is usually with advert contents
        yield results


class LrtSpider(MightySpider):

    def __init__(self, **kwargs):
        self.n_sitemaps = 10
        super().__init__(name="lrt", auto_update=False, **kwargs)

    @staticmethod
    def download_sitemap(target_final_file):
        target_file = target_final_file.parent / (target_final_file.name + ".gz")
        file_url = f"https://www.lrt.lt/servisai/sitemap/{target_final_file.name + '.gz'}"
        with requests.get(file_url, stream=True) as r:
            with open(target_file, 'wb') as f:
                shutil.copyfileobj(r.raw, f)
        with gzip.open(target_file, 'rb') as f_in:
            with open(target_final_file, 'wb') as f_out:
                shutil.copyfileobj(f_in, f_out)
        target_file.unlink()

    def start_requests(self):
        target_folder = Path(__file__).parent / 'sitemaps'/ f"{self.name}_sitemaps"
        target_folder.mkdir(parents=True, exist_ok=True)
        self.start_urls = []

        for i in range(1, self.n_sitemaps+1):
            target_file = target_folder / f"sitemap{i}.xml"
            if not target_file.exists():
                self.download_sitemap(target_file)
            sitemap = target_file.absolute().as_uri()
            yield scrapy.Request(sitemap, callback=self.parse_sitemap, cb_kwargs={"sitemap": sitemap})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        for k in ["lrt_section", "lrt_authors"]:  # , "description"
            results[k] = response.xpath(f'head/meta[@property="{k}"]/@content').get()

        only_this_article_cond = ' and ancestor::div[@class="article-content js-text-selection"]'
        p_selection_node = f'//p[@class="text-lead"{only_this_article_cond} and not(ancestor::button)]'
        results["description2"] = self.extract_paragraphs(response, p_selection_node)

        p_selection_node = f'//p[not(@class="text-lead"){only_this_article_cond}]'
        results["main"] = self.extract_paragraphs(response, p_selection_node)

        p_selection_node = f'//div[{only_this_article_cond[5:]}] | {p_selection_node}'
        results['some_text'] = self.extract_paragraphs(response, p_selection_node)

        if results['main'] == results['some_text']:
            results['some_text'] = None
            # some_text is usually with advert contents
        yield results


class TV3Spider(MightySpider):
    def __init__(self, **kwargs):
        self.start_urls = ['https://www.tv3.lt/sitemap.xml']
        super().__init__(name="tv3", **kwargs)

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]

        results['date'] = response.xpath('//div[@class="articleDate"]/text()').get()
        results['author'] = response.xpath('//a[@class="authorName"]/text()').get()
        results['tags'] = response.xpath('//div[@class="tags"]/div[@class="tag"]/a/text()').getall()

        # description
        ancestor = 'ancestor::div[@class="first-par-1100"]'
        p_selection_node = f'//p[{ancestor}]'
        results['description2'] = self.extract_paragraphs(response, p_selection_node)

        # main
        ancestor = 'ancestor::div[@class="article-text-container"]'
        exclude = ' and not(ancestor::div[@class="articleSeeAlsoContainer"])'
        p_selection_node = f'//p[{ancestor}{exclude}] | //h2[{ancestor}{exclude}]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        yield results


class LrytasSpider(MightySpider):
    def __init__(self, start=1, end=30335, **kwargs):
        self.sitemap = f"{start}_to_{end}"
        self.start = start
        self.end = end
        super().__init__(name="lrytas", auto_update=False, **kwargs)

    def start_requests(self):
        for page in range(self.start, self.end):
            if page in self.existing_urls["sitemap"]:
                continue
            url = f"https://kolumbus-api.lrytas.lt/query/?categoryterm=/lrytas/*&count=30&type=Articolo&page={page}"

            yield Request(url,  callback=self.parse_article, dont_filter=True,
                          cb_kwargs={'url': page, 'sitemap': 'sitemap'})
            self.existing_urls["sitemap"].add(page)

    def parse_article(self, response, url, sitemap):
        skipped = 0
        for r in response.json()["result"]:
            prop = r["props"]
            rezults = {}

            for k in ["read_count", "fb_shares"]:
                rezults[k] = r[k] if k in r else None

            dsd = {'pubfromdate': 'date', 'summary': 'description', 'title': 'title', 'href': 'href',
                   'tags': 'tags', "commentCount": "commentCount"}
            for k, v in dsd.items():
                rezults[v] = prop[k] if k in prop else None

            if rezults['date'] is None:
                continue
            part = r['id']
            sitemap = pd.Timestamp(rezults['date']).strftime("%Y-%m")

            if part in self.existing_urls[sitemap]:
                skipped += 1
                continue

            for k in ["categories", "contributors", "topics"]:
                rezults[k] = ", ".join([i["name"] for i in prop[k]]) if k in prop else None

            if "content_with_placeholder" in prop:
                rrr = Selector(text=prop["content_with_placeholder"])
                rrr.text = prop["content_with_placeholder"]
                rezults['main'] = self.extract_paragraphs(rrr, "//p[not(child::span)]")
            rezults['sitemap'] = sitemap
            rezults['url'] = part
            self.existing_urls[sitemap].add(part)

            yield rezults

class PropatriaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['http://www.propatria.lt/sitemap.xml']
        super().__init__(name="propatria", **kwargs)

    def parse_article(self, response, url, sitemap):
        # //h1[contains(@class, "title")]/text()
        results = list(super().parse_article(response, url, sitemap))[0]
        results['date'] = response.xpath('//abbr[@itemprop="datePublished"]/@title').get()
        results['tags'] = response.xpath('//div[@class="tags"]/a/text()').getall()
        results['comments'] = response.xpath('//div[@class="comment"]/a/text()').get()

        parent = '//div[@itemprop="articleBody"]'
        p_selection_node = f'{parent}/text()|{parent}/i/text()|{parent}/a/text()'
        response_ = self.replace_br_i_em(response)
        if response is not None:
            pieces = response_.xpath(p_selection_node).getall()
            pieces = self.paragraph_from_pieces(pieces)
            if pieces is not None:
                results['description2'] = self.restore_br_i_em(pieces)

        results['description3'] = response.xpath('(//meta[@property="og:description"])[2]/@content').get()

        p_selection_node = '//div[ancestor::div[@itemprop="articleBody"]] | //p[ancestor::div[@itemprop="articleBody"]]'
        # p_selection_node += ' | //ancestor::div[@itemprop="articleBody"]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class LaikmetisSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.laikmetis.lt/sitemap.xml']
        super().__init__(name="laikmetis", **kwargs)

    def sitemap_is_good(self, sitemap):
        return "post-sitemap" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['tags'] = response.xpath('//ul[@class="tdb-tags"]/li/a/text()').getall()
        results['views'] = response.xpath('//span[contains(@class, "td-nr-views")]/text()').get()
        results['author'] = response.xpath('//div[child::span[contains(text(), "AUTORIUS")]]/a/text()').get()

        p_selection_node = '//p[ancestor::div[@class="tdb-block-inner td-fix-index" and ancestor::div[@class="wpb_wrapper"]] and not(ancestor::blockquote) and not(ancestor::div[@class="comments"])]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class EtapliusSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.laikmetis.lt/sitemap.xml']  #todo
        super().__init__(name="etaplius", join=True, auto_update=False,
                         articles_xpath='//a[@class="search-page-article-title"]/@href',
                         **kwargs)

    def start_requests(self):
        self.logger.info(f"we already have {len(self.existing_urls)} articles")

        lst = [
            # ("unikalu", 5),
            #    ("ivykskaledustebuklas", 4),
               ("aktualijos", 5671),
               ("politika", 825),
               ("kultura", 1796), ("verslas", 496), ("kriminalai", 4049), ("sveikata", 926)]
        for cat, n in lst:
            for i in range(1, n // 10):
                url = f"https://www.etaplius.lt/{cat}?puslapis={i}?"
                yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
                                     cb_kwargs={"sitemap": cat}, meta={'page': i})


        # lst = [("aktualijos", 1671)]
        # for cat, n in lst:
        #     for i in range(n, max(n-1000-1, 1), -1):
        #         url = f"https://www.etaplius.lt/{cat}?puslapis={i}?"
        #         yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
        #                              cb_kwargs={"sitemap": cat}, meta={'page': i})
        # lst = [("unikalu", 5), ("ivykskaledustebuklas", 4), ("aktualijos", 5671), ("politika", 825),
        #        ("kultura", 1796), ("verslas", 496), ("kriminalai", 4049), ("sveikata", 926)]
        # for cat, n in lst[::-1]:
        #     for i in range(1, n + 1):
        #         url = f"https://www.etaplius.lt/{cat}?puslapis={i}?"
        #         yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
        #                              cb_kwargs={"sitemap": cat}, meta={'page': i})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['date'] = response.xpath('//span[@data-date-published]/@data-date-published').get()
        results['author'] = response.xpath('//div[contains(@class, "article-info-block-author")]/text()').get()

        p_selection_node = '//p[ancestor::div[@class="article-intro-paragraph"] and ancestor:: div[@class="article-content"]]'
        results['description2'] = self.extract_paragraphs(response, p_selection_node)

        p_selection_node = '//div[@class="text-pp"][1]/p'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class SkrastasSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.skrastas.lt/sitemap.xml']
        super().__init__(name="skrastas", **kwargs)

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@class="row"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        results['date'] = response.xpath('//div[@class="node-created"]/text()').get()
        results['author'] = response.xpath('//div[@class="node-source-name"]/text()').getall()
        yield results

class KaunoziniosSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://kaunozinios.lt/sitemap.xml']
        super().__init__(name="kaunozinios", **kwargs)

    def sitemap_is_good(self, sitemap):
        return "sitemap-pt-post" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        context = response.xpath('head/script[@type="application/ld+json" and contains(text(), "publish")]/text()').get()
        if context is not None:
            for k, v in {':false': ':False', ':true': ':True', ':null': ':None'}.items():
                context = context.replace(k, v)
            context = ast.literal_eval(context)['@graph']
            articl = [i for i in context if i.get('@type') == 'Article']
            if len(articl) > 0:
                articl = articl[0]
                results['date'] = articl.get('datePublished')
                results['title'] = articl.get('headline')
                results['section'] = articl.get('articleSection')

        if results['title'] is None:
            results['title'] = response.xpath('//h1[@class="entry-title"]/text()').get()  # .xpath('//title/text()').get()
        p_selection_node = '//p[ancestor::div[contains(@class, "td-post-content")]]'
        p_selection_node += ' | //h2[ancestor::div[contains(@class, "td-post-content")]]'
        p_selection_node += ' | //ul[ancestor::div[contains(@class, "td-post-content")]]/li'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class MokslolietuvaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['http://mokslolietuva.lt/sitemap.xml.gz']
        super().__init__(name="mokslolietuva", **kwargs)

    def sitemap_is_good(self, sitemap):
        return "sitemap-pt-post" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@itemprop="articleBody"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class VorutaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['http://www.voruta.lt/sitemap.xml']
        super().__init__(name="voruta", **kwargs)

    def sitemap_is_good(self, sitemap):
        return "sitemap-pt-post" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['author'] = response.xpath('//span[contains(text(), "Autorius")]/a/text()').get()
        notnot = 'not(@class="date") and not(child::img) and not(contains(@class, "post_bottom"))'
        p_selection_node = f'//div[@class="single_post"]/div[contains(@id, "post")]/p[{notnot}]'
        p_selection_node += f' | //div[@class="single_post"]/div[contains(@id, "post")]/h3[{notnot}]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class VintazozenklaiSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://vintazozenklai.lt/post-sitemap.xml']
        super().__init__(name="vintazozenklai", **kwargs)

    def parse(self, response):
        yield from self.parse_sitemap(response, 'sitemap')

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['author'] = response.xpath('//span[@class="author vcard"]/a/text()').get()
        # p_selection_node = '(//h2[contains(@class, "elementor-heading-title")])[1]'
        # results['description2'] = self.extract_paragraphs(response, p_selection_node)

        p_selection_node = '//p[ancestor::div[@class="entry-content"]] | //h2[ancestor::div[@class="entry-content"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


class SavaiteSpider(MightySpider):

    def __init__(self, **kwargs):
        super().__init__(name="savaite", articles_xpath='//div[contains(@class, "shortstory")]/a/@href',
                         auto_update=False, **kwargs)

    def start_requests(self):
        for cat, n_pages  in [('lietuva', 156), ('pasaulis', 60), ('sveikata', 48), ('patarimu-muge', 63),
                             ('sportas', 5), ('knygos', 14), ('savaitesgidas', 31), ('idomybes', 54)]:
            for page in range(1, n_pages+1):
                yield Request(url=f"https://www.savaite.lt/{cat}/page/{page}/",
                              callback=self.parse_sitemap, dont_filter=True,
                              cb_kwargs={"sitemap": cat}, meta={'page': page})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@id="newsSideLeft"] and not(parent::div[contains(@class,"news_p")])]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        # remember to sometimes remove the last paragraph
        yield results

class LietuviuzodynasSpider(MightySpider):
    # cia rasiniai, labai daug klaidu
    def __init__(self, **kwargs):
        super().__init__(name="lietuviuzodynas", articles_xpath='//div[@class="content-item"]/a/@href',
                         auto_update=False, **kwargs)

    def start_requests(self):
        for cat, n_pages in [('lietuviu-kalba', 169), ('aplinkosauga', 17), ('apskaita', 13), ('astronomija', 12),
                             ('biologija', 63), ('chemija', 28), ('daile', 20), ('draudimas', 1), ('ekonomika', 126),
                              ('etika', 15), ('filologija', 6), ('filosofija', 42), ('finansai', 19),
                              ('fizika', 27), ('geodezija', 1), ('geografija', 56), ('geologija', 4),
                              ('informatika', 44), ('inzinerija', 3), ('istorija', 108), ('kalbos-kultura', 3),
                              ('komunikacijos', 11), ('kuno-kultura', 9), ('logistika', 2), ('lotynu-kalba', 1),
                              ('maisto-pramone', 8), ('matematika', 11), ('mechanika', 10), ('medicina', 28),
                              ('muzika', 17), ('pedagogika', 31), ('politologija', 35), ('prekyba', 1),
                              ('psichologija', 56), ('rastvedyba', 4), ('religija', 10), ('rinkodara-marketingas', 9),
                              ('socialinis-darbas', 4), ('sociologija', 32), ('sportas', 5), ('statistika', 1),
                              ('statyba', 7), ('sveikata', 3), ('teise', 75), ('tikyba', 5), ('turizmas', 2),
                              ('vadyba', 100), ('verslo-planai', 3), ('viesasis-administravimas', 2),
                              ('zemes-ukis', 10)]:
            for page in range(1, n_pages+1):
                yield Request(url=f"https://mokslai.lietuviuzodynas.lt/{cat}/page/{page}",
                              callback=self.parse_sitemap, dont_filter=True,
                              cb_kwargs={"sitemap": cat}, meta={'page': page})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@class="single-content"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        # remember to sometimes remove the last paragraph
        yield results


class VlkkSpider(MightySpider):
    def __init__(self, **kwargs):
        super().__init__(name="vlkk", articles_xpath='//div[@class="page-header"]/h2/a/@href', join=True,
                         auto_update=False, **kwargs)

    def start_requests(self):
        # visi diktantai yra čia: http://www.vlkk.lt/konsultacijos/6715-nacionalinis-diktantas
        for cat, n_pages in [('nutarimai', 180), ('protokoliniai-nutarimai', 220), ('projektai', 10),
                             ('suvestines-nutarimu-redakcijos', 10)]:
            for page in range(0, n_pages+1, 20):
                yield Request(url=f"http://www.vlkk.lt/vlkk-nutarimai/{cat}?start={page}",
                              callback=self.parse_sitemap, dont_filter=True,
                              cb_kwargs={"sitemap": cat}, meta={'page': page})

        for cat, n_pages in [('ivykiu-kronika', 370), ('komisijos-posedziai', 160), ('pakomisiu-naujienos', 730),
                             ('programu-naujienos', 400), ('kitos-naujienos', 1180)]:
            for page in range(0, n_pages + 1, 20):
                yield Request(url=f"http://www.vlkk.lt/naujienos/{cat}?start={page}",
                              callback=self.parse_sitemap, dont_filter=True,
                              cb_kwargs={"sitemap": cat}, meta={'page': page})

        for cat, n_pages in [('80-leksika', 6180), ('83-sintakse', 1120), ('82-rasyba', 880), ('96-vietovardziai', 180),
                             ('84-zodziu-daryba', 800), ('101-vardai-ir-pavardes', 100),
                             ('106-terminologija', 440), ('97-svetimvardziai', 680),
                             ('86-stilius', 20), ('105-sportas', 20), ('89-skyryba', 60),
                             ('88-semantika', 20), ('99-santrumpos', 40),
                             ('102-religija', 20), ('100-pramone', 1), ('79-nuorodos', 1),
                             ('107-neteiktina-svetimybe', 860), ('81-morfologija', 380),
                             ('95-maistas', 680), ('77-leidiniai', 1), ('92-konkursai', 1),
                             ('93-kompiuterija', 360), ('90-kita', 1), ('85-kirciavimas-ir-tartis', 280),
                             ('98-kilme', 20), ('103-kanceliarine-kalba', 360), ('91-kalbos-politika', 1),
                             ('78-idomu', 20), ('87-enciklopedija', 60), ('94-botanika', 140), ('104-apranga', 160)]:
            for page in range(0, n_pages+1, 20):
                yield Request(url=f"http://www.vlkk.lt/konsultacijos/zymes/{cat}?start={page}",
                              callback=self.parse_sitemap, dont_filter=True,
                              cb_kwargs={"sitemap": cat}, meta={'page': page})
    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@class="wysiwyg clearfix"]] | //ul[ancestor::div[@class="wysiwyg clearfix"]]/li'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        # it cannot scrape title of the second. Why???
        p_selection_node = '//p[ancestor::div[@class="page-header"]] | //ul[ancestor::div[@class="page-header"]]/li'
        results['title'] = self.extract_paragraphs(response, p_selection_node)
        # remember to sometimes remove the last paragraph
        yield results


class RespublikaSpider(MightySpider):
    def __init__(self, **kwargs):
        super().__init__(name="respublika", auto_update=False, **kwargs)

    def start_requests(self):
        self.logger.info(f"we already have {len(self.existing_urls)} articles")

        yield FormRequest(url="https://www.respublika.lt/lt/naujienos/,archyvas.1",
                    formdata={'year': '2022', 'month': '1', 'day': '5', "_": ''},
                    callback=self.parse_sitemap, cb_kwargs={"sitemap": "k"}, meta={'page': "i"})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        p_selection_node = '//p[ancestor::div[@class="wysiwyg clearfix"]] | //ul[ancestor::div[@class="wysiwyg clearfix"]]/li'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        # it cannot scrape title of the second. Why???
        p_selection_node = '//p[ancestor::div[@class="page-header"]] | //ul[ancestor::div[@class="page-header"]]/li'
        results['title'] = self.extract_paragraphs(response, p_selection_node)
        # remember to sometimes remove the last paragraph
        yield results


class VLMedicinaSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://www.vlmedicina.lt/sitemap.xml']
        super().__init__(name="vlmedicina", **kwargs)


    def start_requests(self):
        self.logger.info(f"we already have {len(self.existing_urls)} articles")
        url = 'https://www.vlmedicina.lt/sitemap.xml'
        yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
                             cb_kwargs={"sitemap": 'cat'}, meta={'page': 0})


    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        if results['title'] is None:
            return
        source_and_date_selection_node = '//text()[ancestor::div[@class="str_name_nrdata"]]'

        uu = response.xpath(source_and_date_selection_node).getall()
        uu = self.paragraph_from_pieces(uu)
        results['author'], results['date'] = uu.rsplit(' | ', 1)

        p_selection_node = '//p[ancestor::div[@class="teksas_naujienos"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        yield results

class ZtcentrasSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://ztcentras.lt/wp-sitemap-posts-post-1.xml']
        super().__init__(name="ztcentras", **kwargs)

    def start_requests(self):
        self.logger.info(f"we already have {len(self.existing_urls)} articles")
        url = 'https://ztcentras.lt/wp-sitemap-posts-post-1.xml'
        yield scrapy.Request(url, callback=self.parse_sitemap, dont_filter=True,
                             cb_kwargs={"sitemap": 'cat'}, meta={'page': 0})

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['title'] = response.xpath('head/title/text()').get().split(' | ')[1]
        results['date'] = response.xpath('//text()[ancestor::span[@class="time"]]').get()
        if results['date'] is None:
            return

        p_selection_node = '//p[ancestor::div[@class="post_text_inner"]]|//li[ancestor::div[@class="post_text_inner"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)

        yield results



class AktualijosSpider(MightySpider):

    def __init__(self, **kwargs):
        self.start_urls = ['https://aktualijos.lt/sitemap.xml']
        # todo: login
        super().__init__(name="aktualijos", **kwargs)

    def sitemap_is_good(self, sitemap):
        return "sitemap-pt-post" in sitemap

    def parse_article(self, response, url, sitemap):
        results = list(super().parse_article(response, url, sitemap))[0]
        results['title'] = response.xpath('//text()[ancestor::h1[@class="entry-title"]]').get()
        results['date'] = response.xpath('//time/@datetime').get()
        # notnot = 'not(@class="date") and not(child::img) and not(contains(@class, "post_bottom"))'
        # p_selection_node = f'//div[@class="single_post"]/div[contains(@id, "post")]/p[{notnot}]'
        # p_selection_node += f' | //div[@class="single_post"]/div[contains(@id, "post")]/h3[{notnot}]'
        p_selection_node = '//p[ancestor::div[@class="entry-content"]]'
        results['main'] = self.extract_paragraphs(response, p_selection_node)
        yield results


# eilerasciai.lt
# class MySpider(scrapy.Spider):
#     name = "MySpider"
#     root = 'http://www.eilerasciai.lt/'
#     author = 'Salomėja Nėris'
#     next_page = 'page/{}/'
#     xpath = {'title': '//div[@class="post-headline"]/h1/text()',
#              'body': '//*[@class="post-bodycopy clearfix"]/p[position()>1]/text()',
#              'poems': '//*[@class="post-headline"]/h2/a/@href',
#              'pages': '//*[@class="pages"]/text()'}
#     start_urls = [root]
#
#     custom_settings = {
#         'USER_AGENT': "Mozilla/5.0 (Windows NT 6.1; WOW64; rv:12.0) Gecko/20100101 Firefox/12.0",
#         'DOWNLOAD_DELAY': 1,
#         'ITEM_PIPELINES': {'__main__.PoemPipeline': 300}
#     }
#
#     def parse(self, response):
#         for author_xpath in response.xpath('//*[@class="tagcloud"]/a'):
#             author = author_xpath.xpath('text()').extract()[0]
#             author_url = author_xpath.xpath('@href').extract()[0]
#             yield Request(author_url, callback=self.parse_author, meta={'author': author})
#
#     def parse_author(self, response):
#         yield Request(response.url, callback=self.parse_page, meta={'author': response.meta.get('author')})
#         # loop through all other pages
#         n_pages = int(response.xpath(self.xpath['pages']).extract()[0].split(' ')[-1])
#         for url in [response.url + self.next_page.format(i) for i in range(2, n_pages + 1)]:
#             yield Request(url, callback=self.parse_page, meta={'author': response.meta.get('author')})
#
#     def parse_page(self, response):
#         # find all poems in a page and send to parse them individually
#         for poem in response.xpath(self.xpath['poems']).extract():
#             yield Request(poem, callback=self.parse_poem, meta={'author': response.meta.get('author')})
#
#     def parse_poem(self, response):
#         title = response.xpath(self.xpath['title']).extract()[0]
#         body = response.xpath(self.xpath['body']).extract()
#         body = ''.join([(i if i.startswith('\n') else '\n\n' + i) for i in body])
#         yield {'author': response.meta.get('author'), 'title': title, 'body': body}



def start_crawling(spiders_list, log_file='scraping_oo_uu_ii.log'):
    # USER_AGENTS = pd.read_csv("https://github.com/yusuzech/top-50-user-agents/raw/master/user_agent.csv")
    s = Settings({
        'AUTOTHROTTLE_ENABLED': True,
        'DOWNLOAD_DELAY': 2,
        'DOWNLOAD_FAIL_ON_DATALOSS': False,
        'ITEM_PIPELINES': {'main.ArticlesPipeline': 300},
        'LOG_FILE': log_file,
        'LOG_LEVEL': 'INFO',
        'COOKIES_ENABLED': False,
        'USER_AGENT': "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/60.0.3112.113 Safari/537.36" #USER_AGENTS.loc[random.randint(0, 49), "User agent"]
    })
    process = CrawlerProcess(settings=s)
    for spider, kwargs in spiders_list:
        process.crawl(spider, **kwargs)
    process.start()

SPIDERS = {
    'konstanta': KonstantaSpider, 'delfi': DelfiSpider, 'sputniknews': SputnikSpider, 'ekspertai': EkspertaiSpider,
    'bukimevieningi': BukimevieningiSpider, 've': VeSpider, 'vaikystes-sodas': VaikystesSodasSpider,
    'vaikams': VaikamsSpider, 'regionunaujienos': RegionuNaujienosSpider, 'manoteises': ManoteisesSpider,
    'literaturairmenas': LiteraturaIrMenasSpider, 'nulis': NulisSpider, 'ruvi': RuviSpider,
    'antologija': AntologijaSpider, 'alkas': AlkasSpider, 'xn--altiniai-4wb': SaltiniaiSpider,
    'satenai': SatenaiSpider, 'biblija': BiblijaSpider, 'bernardinai': BernardinaiSpider,
    'kasvyksta': KasVykstaSpider, 'vle': VLESpider, '15min': My15minSpider, 'kauno.diena': KaunoDienaSpider,
    'lrt': LrtSpider, 'tv3': TV3Spider, 'lrytas': LrytasSpider, 'propatria': PropatriaSpider,
    'laikmetis': LaikmetisSpider, 'etaplius': EtapliusSpider, 'kaunozinios': KaunoziniosSpider,
    'skrastas': SkrastasSpider, 'mokslolietuva': MokslolietuvaSpider, 'voruta': VorutaSpider,
    'vintazozenklai': VintazozenklaiSpider, 'savaite': SavaiteSpider, 'lietuviuzodynas': LietuviuzodynasSpider,
    'vlkk': VlkkSpider, 'respublika': RespublikaSpider, 'vlmedicina': VLMedicinaSpider, 'ztcentras': ZtcentrasSpider,
    # 'aktualijos': AktualijosSpider,

}

if __name__ == "__main__":
    # finished = {'antologija', 'xn--altiniai-4wb', 'vaikams', 'biblija', 'ruvi', 'konstanta', 'manoteises',
    #             'propatria', 'vaikystes-sodas', 'laikmetis', 'nulis', 'satenai', 'literaturairmenas', 'delfi',
    #             'bukimevieningi', 'lrytas', 'vintazozenklai', 'kasvyksta', 'skrastas', 'savaite', 'mokslolietuva',
    #             'voruta', 'regionunaujienos', 'ekspertai', 'kaunozinios', 'lietuviuzodynas', 'alkas', 'tv3', '15min',
    #             'bernardinai', 'vlkk', 'lrt', 'vle', 'etaplius', 'sputniknews', 've', 'respublika', 'kauno.diena'}
    #
    # finished -= {'kasvyksta'}
    finished = {'antologija', 'xn--altiniai-4wb', 'vaikams', 'biblija', 'sputniknews', 'vle',
                'tv3',  'lrytas', 'delfi', 'kauno.diena', 've', 'savaite', 'vlkk', 'konstanta',
                # '15min',
                'lrt',
                'kaunozinios', 'bukimevieningi', 'mokslolietuva', 'manoteises', 'lietuviuzodynas',
                'literaturairmenas', 'ruvi', 'nulis', 'vintazozenklai', 'skrastas', 'ekspertai', 'alkas',
                'propatria', 'regionunaujienos', 'laikmetis', 'ztcentras', 'bernardinai', 'vlmedicina'}
    # todo: respublika, alfa, lkz, wikipedia, http://mkp.emokykla.lt/enciklopedija/lt/straipsniai/zeme/retieji_augalai/pievos
    # verslo zinios, https://www.vz.lt/sitemap.xml
    # nara, spauda.lt tavovaikas.lt,  120procentu, 5puslapis.lt
    # papeckys blogspot:
    # https://egidijuspapeckys.blogspot.com/sitemap.xml, https://egidijuspapeckys.blogspot.com/2021/10/zvilgsnis-is-po-sarvo-patria-amv-xp.html
    # https://eur-lex.europa.eu/legal-content/LT/TXT/HTML/?uri=CELEX%3A52022DC0108&from=EN&fbclid=IwAR3v9dNhHHDC5A0kUT2snWo7nWWxfFixvUpzAFb7B4jWZBCTvsq1z6tI9f0

    # todo = {'satenai', "vaikystes-sodas", "voruta", "kauno.diena", "ve"}
    todo = {"15min"}#, "etaplius"}

    log_file_path = Path(__file__).parent / 'logs'
    log_file_path.mkdir(exist_ok=True)
    log_file_path /= pd.Timestamp.now().strftime('%Y-%m-%d-%H-%M.log')
    # spiders_list = [(v, {'data_folder': 'data'}) for k, v in SPIDERS.items() if not (k in finished)]

    spiders_list = [(v, {'data_folder': 'data'}) for k, v in SPIDERS.items() if (k in todo)]
    start_crawling(spiders_list, log_file=str(log_file_path))
    # start_crawling([(VLMedicinaSpider, {'data_folder': 'data'})], log_file=str(log_file_path))