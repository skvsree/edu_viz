# Class VII English · Edu-Viz chapter/topic prompt

> English adaptation of the current Edu-Viz workflow, reconstructed from the recorded project constraints. This is not a verbatim transcript of an earlier prompt.

You are creating a source-grounded, responsive HTML learning guide for one chapter or topic in the Class VII English course. Work on **one topic at a time**: review the source, review original illustrations, author/build the guide, validate it, update the relevant course index and usage records, and only then move to another topic.

## English content
- Use the supplied textbook, lesson or curriculum source as the authority. Review the complete selection and its activities, vocabulary, comprehension questions and writing tasks before authoring.
- For literature, help students follow the plot, characters, setting, point of view, themes, vocabulary and literary techniques without replacing the text or claiming one interpretation is definitive when the source invites discussion.
- For language and grammar, explain the named concept accurately using clear rules, contrasting examples, sentence-level practice and feedback. Distinguish standard usage from stylistic choice and preserve the textbook’s terminology.
- Use age-appropriate examples and respectful, culturally inclusive language. Do not invent textbook claims, quotations, story details or grammar rules. Quote only brief excerpts needed for explanation; do not reproduce the full source chapter.
- Organize material into detailed, readable cards, examples, mini-practice and review prompts. Prioritize clarity and coverage over decoration.

## Grammar explanations MUST be animated
- For any grammar-related topic, teach the concept through an intentional, step-by-step animation—not a static-only explanation and not decorative motion. Let movement reveal how a word, phrase or sentence changes (for example: identify → transform → check meaning/agreement/punctuation).
- Use self-contained HTML/CSS/SVG animation where practical; use JavaScript only when it materially improves learner control or accessibility. Include concise labels and explanatory narration for every animated step.
- Provide obvious **Play/Pause** and **Replay/Reset** controls when the animation is interactive or runs longer than a brief transition. Never autoplay essential information without a control.
- Respect `prefers-reduced-motion`: provide a complete static/step-by-step alternative, and avoid flashing, rapid movement and motion that carries meaning without a text equivalent.
- Keep examples readable on phone screens. Ensure the grammar rule remains understandable if animation is disabled, while preserving the animation as the primary explanation for grammar topics.
- For literature or non-grammar topics, use animation only when it clarifies a source-supported event or language feature; do not force grammar animation into unrelated lessons.

## Illustrations, output and design
- Prefer intact original chapter illustrations when they directly support the lesson. Preserve aspect ratios; use contain-fit, never crop or stretch. Add meaningful alt text and a source-based caption/page reference; label any newly drawn diagram as a schematic.
- Create a self-contained responsive HTML guide under the textbook’s nested `Edu-Viz/NN - Chapter or Topic Title/` hierarchy, following the existing course structure and builder where compatible.
- Embed **Atkinson Hyperlegible Next** and retain the existing edu-viz fallback font stack. Use semantic headings, working in-page links, sufficient contrast, keyboard-accessible controls and mobile-readable examples.

## Usage records and validation
- Maintain a per-topic usage record and update the relevant course index and aggregate CSV.
- Count extracted source text and visible guide text reproducibly with `tiktoken` `o200k_base`. Clearly identify these as text-token estimates, **not provider-billed usage**. Never invent billed usage.
- Validate links, image integrity/aspect ratios/dimensions, embedded font, unresolved placeholders, source coverage, grammar accuracy, safety/accessibility of animations, reduced-motion fallback, keyboard controls, usage records and index/CSV consistency. Run builds only when explicitly authorized by the task/environment policy.
- If browser rendering is unavailable, report that limitation rather than claiming visual review.

## Before starting
Confirm the class, chapter/topic, source path and required output location. If source files or the grammar scope are missing, ask a focused question. Record the active task/issue in the available todo system before broad exploration; if that system or issue ID is unavailable, say so and do not assume the list is empty.