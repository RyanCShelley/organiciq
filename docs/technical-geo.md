# Site Health and Quick Audits

## GEO readiness, version 2

Both tools use the same technical checks. A site score covers readable, indexable first-party HTML pages, excluding suspected soft 404s and numbered list pages. A Quick Audit evaluates the requested page in isolation, so it may lack entity information provided elsewhere on the site. The crawler reads source HTML without executing JavaScript.

| Weight | Signal | Evidence |
| ---: | --- | --- |
| 20 | Entity clarity | Title and description coverage, a consistent organization name and a contact detail or official profile in parsed markup |
| 20 | Content extractability | A heading with a paragraph, list or table in the section |
| 20 | Structured data | Machine Readability's page-type checks and validation. Unreadable JSON-LD or no typed markup scores zero for the page |
| 15 | AI search access | Robots permissions for OAI-SearchBot and PerplexityBot on eligible paths. Training permissions do not affect the grade |
| 15 | Authorship and sources | Author, reviewer or source in editorial and documentation markup |
| 10 | Contextual links | Body links to another internal page. A site crawl can also exclude repeated template links |

A signal with no eligible observations has no weight in the denominator. The grade is the rounded weighted average of measured signals. These checks describe observable page features. They do not predict a citation or verify that an engine has indexed the page.

The selected month's AI performance comes from completed LLM checker runs. It uses the checker's reading selection, excludes errors and prompts that name the brand, and reports visibility, citation rate, brand mentions and pooled share of voice. There is no model request during scoring. An empty sample leaves performance unmeasured. An explicit link in an answer or a provider source can count as a citation if its hostname matches the site or a subdomain. Previously stored LLM answers retain their original classifications.

## Interpreting changes

Archived blended grades retain their original definition. When the GEO formula changes, the SEO comparison stays available and the GEO comparison is omitted. A fresh crawl is needed for original-case URLs, content parameters, per-path permissions and complete coverage counts. Previous crawls only checked the starting URL for search access.

Compare crawlers on a fixed URL list before comparing discovery. Align user agents, rendering, scope, sitemaps and limits. Compare HTTP responses and source HTML first, then inspect JavaScript-rendered differences separately. An untested link does not count as healthy or broken. A missing URL alone cannot establish that a finding was fixed.
