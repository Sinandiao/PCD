# PCD literature screening process

## Retrieval

- Source: PubMed, retrieved on 2026-11-29 using the query in `doc/pcd_pubmed_query.txt`.
- Records retrieved: 6,383 unique PMIDs, stored in `articles` in `data/raw/pcd.sqlite`.
- The query includes PCD, Kartagener syndrome and related terms, and is intentionally broad.

## Initial relevance screening

- Input: title and abstract when available; title only when no abstract is available.
- Method: System One decision model, with the English prompt in `doc/pcd_screening_prompt.json`.
- Criterion: include records about primary ciliary dyskinesia or Kartagener syndrome; exclude clearly unrelated records; flag insufficient evidence as uncertain.
- Results: 3,413 included, 2,798 excluded, 172 uncertain. See `screening_initial`.

## Review of initially uncertain records

- The 172 uncertain records were screened with `qwen3.8-flash` using the same topic criterion. Where evidence was insufficient, the instruction was to include.
- Settings: temperature 0, thinking disabled, up to 20 concurrent requests.
- Results: 138 included and 34 excluded. The combined included set contained 3,551 records. See `screening_rescreen` and `included_before_language_filter`.

## Language filter

- PubMed EFetch language metadata was retrieved for the 3,551 included records. A record was retained if its language list contained `eng`, including multilingual records with English.
- Results: 2,992 retained and 559 excluded; no records lacked a language field. See `pubmed_language` and `included_before_qwen_review`.

## Qwen review of included English records

- All 2,992 retained English records were reviewed with `qwen3.8-flash`, using their title and available abstract. The English instruction is in `scripts/screening/rescreen_english.py`.
- The scope was PCD or Kartagener syndrome, including relevant synonyms and research concerning clinical features, genetics, mechanisms, diagnosis, treatment, epidemiology or models. No species, publication type or date limits were applied. Insufficient or ambiguous evidence was to be included; only clearly irrelevant records were to be excluded.
- Settings: temperature 0, thinking disabled, up to 20 concurrent requests. Raw responses and decisions are recorded in `screening_qwen_english`; the pre-review cohort is preserved in `included_before_qwen_review`.
- The current `included_articles` table contains the final retained records after this review. Automated decisions are not a substitute for human verification.
- Results: 2,986 included and 6 excluded; all 2,992 records received a decision.

## Publication metadata and study design

- Europe PMC MED records were queried for identifiers, publication year, publication types and `isOpenAccess`; 13 PubMed records absent from that index were supplemented with PubMed ESummary, with OA status left unknown. The Europe PMC OA flag describes its own index; `not_marked_open` is not proof that a paper is paywalled. A PMCID is not by itself an OA determination.
- Publication types `Comment`, `Congresses`, `Congress`, and `Conference Abstract` were excluded when explicitly present. In this cohort 84 records were marked `Comment`; none was identified by those conference labels. Other conference material without one of these explicit publication types was not automatically removed. Excluded records and reasons are in `excluded_publication_types`, and the prior cohort in `included_before_publication_type_filter`.
- The remaining 2,902 records were classified from title, available abstract and publication types using Qwen3.8-Flash, temperature 0, thinking disabled, with 20 concurrent requests. Multiple labels are allowed. The initial categories were animal study, cell study, case report, case series, cohort study, review, clinical guideline, other and unclear. Two initially invalid responses were reprocessed after adding clinical trial, case-control and validation-study labels. These are automated suggestions and may require human verification.
- `included_articles` includes PMCID, publication year, DOI, OA status, PubMed publication types and study labels; original metadata and model responses are in `publication_metadata` and `study_classification`. As of this check, 1,249 records have a PMCID, 2,645 a DOI, and all 2,902 a publication year.

## Consolidated database schema

The table names used in the historical steps above describe the schema at the time of those steps. The current database has three tables:

- `articles`: all retrieved records, metadata, language information, intermediate inclusion flags and the final `is_included` flag.
- `screening_results`: results from each screening and classification stage, including model responses and publication-type exclusion reasons. The `stage` column identifies the step.
- `included_articles`: a materialized table of currently included articles and their metadata, synchronized from `articles` by SQLite triggers.

The screening and metadata scripts now use the consolidated schema; see the incremental update instructions below. The consolidation preserved the original data in a recoverable backup in the system Trash.

## Incremental updates after consolidation

Run the following from the project root:

```bash
python3 scripts/retrieval/pubmed_fetch.py
python3 scripts/screening/pcd_pipeline.py
```

The first command uses `doc/pcd_pubmed_query.txt` and adds newly discovered PMIDs to `data/raw/pcd.sqlite`; search bookkeeping is temporary. It fetches new PMIDs only and does not refresh previously downloaded records. The second runs the initial System One decision, Qwen review of uncertain records, PubMed language filtering, Qwen English review, metadata/publication-type filtering, and Qwen study-design classification. Each completed result is saved to the consolidated schema; rerun the command to resume after an error. A new record enters the `included_articles` table only after every applicable step succeeds. Existing classifications are retained, not automatically recomputed when a prompt or external metadata changes.

Use `--limit 5` to process at most five pending records per stage, `--workers 20` to set Qwen/System One concurrency, or `--stage initial|uncertain_review|language|english_review|metadata|study_classification` to run one stage. The stage-specific scripts call the same implementation: `screen_pcd.py`, `rescreen_uncertain.py`, `filter_pubmed_language.py`, `rescreen_english.py`, and `enrich_and_classify.py`. `fill_unmatched_pubmed.py` runs the pending metadata stage; it does not refresh records already checked. Do not run `consolidate_database.py` again on the consolidated database.

Configuration is read from the project `.env`: QWEN_API_KEY and QWEN_BASE_URL, optionally SYSTEMONE_URL, SYSTEMONE_MODEL, DASHSCOPE_API_KEY, NCBI_EMAIL and NCBI_API_KEY. System One uses the configured workspace endpoint and Qwen uses `qwen3.8-flash` with temperature 0 and thinking disabled. The metadata step obtains publication types from PubMed EFetch and OA flags from Europe PMC; a Europe PMC lookup with no match leaves OA status unknown. Requests can incur API charges. Update inclusion state and metadata through the pipeline or the `articles` table; triggers synchronize `included_articles`. Direct edits to `included_articles` are not propagated back.


## PMC open-access full texts

Run `python3 scripts/fulltext/download_fulltext.py` after updating the cohort to check included records with PMCIDs, plus those marked open access but without a PMCID. The script consults the PMC Article Dataset metadata, downloads reusable open-access article XML from the PMC Cloud Service, validates XML and any supplied MD5 checksum, and records a project-relative path and status in `articles` and `included_articles`. It skips already checked records and retries prior errors. Other sources of open full text are not exhaustively searched. PMC dataset license information is recorded when available; consult each article's license before reuse.

Full text fields: `fulltext_path`, `fulltext_status` (`downloaded`, `unavailable`, `error`, or NULL when not checked), `fulltext_license`, `fulltext_source`, `fulltext_checked_at`, and `fulltext_error`. XML files are under `data/fulltext/pmc_xml/`.

## Additional open-access sources

For included records still without files, OpenAlex DOI metadata was queried for locations marked open access. Accessible PDF links were downloaded only after PDF parsing and identity checks against the DOI or title. OA locations and candidate outcomes are cached in `outputs/cache/openalex_oa_locations.json` and `outputs/logs/other_oa_attempts.jsonl`. PDF files are stored in `data/fulltext/other_oa/`. Three open-access book chapters were also obtained as XML through the Europe PMC SOAP `getBookXML` API and stored in `data/fulltext/europe_pmc_books/`. The source URL and available license are recorded in the database. Publisher access restrictions and missing OA links limit coverage; absence of a downloaded file does not prove that no OA version exists. OA licenses vary by source and version.

## Full-text Markdown extraction

Run `python3 scripts/fulltext/convert_fulltext_to_md.py` after downloading new full texts. The script converts JATS articles and BITS book chapters to Markdown; it uses Poppler `pdftotext` for PDFs and records project-relative paths in `articles.markdown_path` and `included_articles.markdown_path`. Completed files are skipped, and missing files or extraction errors are logged in `outputs/logs/fulltext_conversion.jsonl`. Original XML and PDFs remain available. The XML converter omits its complete XML appendix by default (use `--include-xml` for standalone conversion when needed). Complex XML structures may remain as XML blocks; PDF extraction can retain line breaks, headers, column-order errors or missing text and does not run OCR. Review quality before downstream NLP.

JATS tables with `rowspan` or `colspan` are expanded into rectangular Markdown tables; text from merged cells is repeated across the cells they cover. Header rows, captions and table notes are retained. Image-only tables cannot be recovered from XML text; their Markdown files contain an explicit notice and the source image reference instead.

### Image-only table recovery

Five tables in four articles were present only as images in their XML. Their six source images and corresponding PMC publisher PDFs are retained under `data/fulltext/table_images/`. Tesseract text/TSV outputs and table sidecars are under `data/processed/table_ocr/`. The Markdown converter incorporates those sidecars when regenerating the four articles. Because image OCR produced errors, displayed table text comes from the matching PDF text layer; three tables are formatted as Markdown tables, while two multi-line tables preserve PDF text layout. Numerical values, gene variants, and column alignment should be checked against the linked original images before use. `scripts/fulltext/recover_image_tables.py` regenerates the OCR and sidecars from these local source files.
