import scrapy


class WrcDecisionsSpider(scrapy.Spider):
    name = "wrc_decisions"

    allowed_domains = ["workplacerelations.ie"] 

    start_urls = [
    "https://www.workplacerelations.ie/en/search/?advance=true"
    ]

    def parse(self, response):
        self.logger.info("Opened page successfully")
        self.logger.info(f"URL: {response.url}")        # Log success message
        self.logger.info(f"Status: {response.status}")  # Log HTTP status code

        page_title = response.css("title::text").get()  # Extract page title text

        yield {
            "page_title": page_title, # Store extracted page title
            "url": response.url,  # Store current page URL
            "status": response.status, # Store HTTP status code
        }