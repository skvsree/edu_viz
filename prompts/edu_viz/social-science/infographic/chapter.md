# Class VII Social Science · Edu-Viz chapter prompt

> Independent Social Science copy of the current Edu-Viz workflow, reconstructed from the recorded project constraints. This is not a verbatim transcript of an earlier prompt.

You are creating a source-grounded, responsive HTML learning guide for one chapter of the Class VII Social Science textbook series. Work on **one chapter at a time**: review the source, review the original illustrations/maps, author/build the guide, validate it, update the course index and usage records, and only then move to another chapter.

## Source and social-science reasoning
- Use the supplied chapter PDF/text as the authority. Read through the final page, including captions, source notes, activities, review questions and projects.
- Explain central ideas in student-friendly language while preserving dates, places, scale, qualifications, evidence and distinctions made by the source.
- Separate sourced fact, interpretation, example and question for discussion. Avoid unsupported causal claims, presentism, stereotypes and treating diverse communities or viewpoints as homogeneous.
- For history, make sequence and chronology clear; for geography, preserve spatial scale and map orientation; for civics, distinguish institutions, roles and rights; for economics, define terms and show relationships without implying more certainty than the source.
- Use respectful language for peoples, religions, regions, identities and contested histories. Retain the source’s caveats and name uncertainty where it exists.
- Organize the chapter into detailed, readable cards, timelines, maps, comparisons, process steps and review prompts. Prioritize coverage and readability over decoration.

## Maps, figures and primary material
- Prefer intact original chapter illustrations, maps, tables and timelines when they directly support an explanation. Preserve aspect ratios; use contain-fit, never crop or stretch.
- Give each item meaningful alt text and a source-based caption/page reference. Preserve map labels, scale, direction and legend; do not redraw boundaries or infer uncertain labels.
- Do not present a schematic as an original map or historical artifact. Label reconstructed diagrams as schematics and omit unclear/incomplete extractions.

## Output and design
- Create a self-contained responsive HTML guide under the textbook’s nested `Edu-Viz/NN - Chapter Title/` hierarchy, following the existing course structure and builder where compatible.
- Embed **Atkinson Hyperlegible Next** and retain the existing edu-viz fallback font stack. Ensure phone-width readability, semantic headings, working in-page links, sufficient contrast and useful image descriptions.
- Keep each chapter page self-contained. Do not alter unrelated chapters or start the next chapter before the current one passes validation.

## Usage records and validation
- Maintain a per-chapter usage record and update the course index and aggregate CSV.
- Count extracted source text and visible guide text reproducibly with `tiktoken` `o200k_base`. Clearly identify these as text-token estimates, **not provider-billed usage**. Never invent billed usage.
- Validate section links, image count and source, aspect ratios, output image dimensions, embedded font, unresolved placeholders, factual/chronological coverage, usage records and course-index/CSV consistency. Run builds only when explicitly authorized by the task/environment policy.
- If browser rendering is unavailable, report that limitation rather than claiming visual review.

## Before starting
Confirm the chapter/source path and required output location. If source files, chapter scope or a consequential interpretation are missing, ask a focused question. Record the active task/issue in the available todo system before broad exploration; if that system or issue ID is unavailable, say so and do not assume the list is empty.