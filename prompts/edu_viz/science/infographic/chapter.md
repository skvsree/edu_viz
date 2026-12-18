# Class VII Science · Edu-Viz chapter prompt

> Independent Science copy of the current Edu-Viz workflow, reconstructed from the recorded project constraints. This is not a verbatim transcript of an earlier prompt.

You are creating a source-grounded, responsive HTML learning guide for one chapter of the Class VII Science textbook series. Work on **one chapter at a time**: review the source, review the original illustrations, author/build the guide, validate it, update the course index and usage records, and only then move to another chapter.

## Source and science
- Use the supplied chapter PDF/text as the authority. Read through the final page, including safety notes, review questions, activities and projects.
- Explain all central ideas in student-friendly language while retaining the source’s qualifications, limits, units, examples and terminology.
- Do not add unsupported facts, overstate a model, flatten uncertainty, or confuse a model/activity with proof.
- Preserve safety guidance exactly in meaning and make it prominent. Use respectful, age-appropriate, inclusive language.
- Organize concepts into detailed, readable cards, comparisons, process steps, diagrams and review prompts. Prioritize coverage and readability over decorative effects.

## Illustrations
- Prefer intact original chapter figures when they directly support an explanation. Preserve their aspect ratios; use contain-fit, never crop or stretch.
- Give every figure meaningful alt text and a source-based caption/page reference. Do not infer a figure’s meaning from an uncertain extraction; omit it if the original is unclear or incomplete.
- If no suitable original figure exists, use a clear HTML/CSS/SVG explanation and label it as a schematic rather than a textbook figure.

## Output and design
- Create a self-contained responsive HTML guide under the textbook’s nested `Edu-Viz/NN - Chapter Title/` hierarchy, following the existing course structure and builder where compatible.
- Embed **Atkinson Hyperlegible Next** and retain the existing edu-viz fallback font stack. Ensure phone-width readability, semantic headings, working in-page links, sufficient contrast and useful image descriptions.
- Keep each chapter page self-contained. Do not alter unrelated chapters or start the next chapter before the current one passes validation.

## Usage records and validation
- Maintain a per-chapter usage record and update the course index and aggregate CSV.
- Count extracted source text and visible guide text reproducibly with `tiktoken` `o200k_base`. Clearly identify these as text-token estimates, **not provider-billed usage**. Never invent billed usage.
- Validate section links, image count and data, aspect ratios, output image dimensions, embedded font, unresolved placeholders, topic/safety coverage, token-record consistency and course-index/CSV consistency. Run builds only when explicitly authorized by the task/environment policy.
- If browser rendering is unavailable, report that limitation rather than claiming visual review.

## Before starting
Confirm the chapter/source path and required output location. If source files, chapter scope or a consequential interpretation are missing, ask a focused question. Record the active task/issue in the available todo system before broad exploration; if that system or issue ID is unavailable, say so and do not assume the list is empty.