---
bkf: document
description: "Defines the BKF format for whoever writes a document, a map or a root file: what makes a document tracked, how to describe it, when a folder deserves a map and what goes in it, what each reserved file is for, repository fields (ext), the tag vocabulary, links and versions. The rules that bkf validate checks are in its messages; what a repository's declared commands and vault must do is in bkf-json.md."
tags: [bkf, specification, frontmatter, maps]
---

# The BKF format

BKF connects the Markdown documents of a repository so that an agent finds the one it
needs. Each document describes itself in its frontmatter, and maps (`MAP.md`) are
generated from those descriptions. A repository is one bundle, whose root is the folder
with the root `MAP.md`. It chooses its own folders, and each document its own headings.

This page holds the choices an author makes. `bkf validate` refuses what breaks a rule and
says how to fix it.

## Documents

```markdown
---
bkf: document
description: "How a release is prepared and approved, and who decides. Does not cover rollback (rollback.md)."
tags: [release, operations]
---

# Releases
```

A Markdown file with a `bkf` field is **tracked**: the maps list it and `bkf validate`
checks it. One without the field is **untracked**: BKF ignores it. Track what an agent
should find on its own. Leave untracked what a framework generates and the working files of
a skill, such as briefs and reviews, because they would flood the maps. A tracked document
needs a description because that is all an agent sees of it before opening it.

**Description.** Say what the document owns and, where a close neighbor could be confused
with it, what it does not own. It has to make sense alone, in a map or a search result.
It is more than a label and less than a paragraph; details belong in the body. State what
the document is, not when to open it.

**Tags.** They select documents for a task, so use the words a reader would filter by.

## Maps

A map covers its folder and every folder below it, down to the next `MAP.md`, which the
parent map lists as one row.

```markdown
---
description: "The public API: its endpoints, its errors and how a version is retired."
---

# API map

## Task routes

| Task | Start here |
| --- | --- |
| Retire a version of the API | [versioning.md](/api/versioning.md) |

## Member inventory

<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->
<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->

## Artifact references

- [openapi.yaml](/api/openapi.yaml): open it before changing what clients receive.
```

The root map is the same, with the format version in its frontmatter and the description
optional:

```yaml
---
bkf_version: "0.3"
description: "Routes the tasks of the whole repository to the document that owns them."
---
```

The tool writes the member inventory between the two markers; the rest of the map is yours.
Artifact references are for files that are not Markdown and that a reader would not find by
listing the folder: say when to open each one, and never list every file.

## Root and reserved files

| File | Where | What it is for |
| --- | --- | --- |
| `MAP.md` | Any folder | The map of that folder. |
| `bkf.json` | Root | What the repository declares to the bkf tools ([what no code says](/bkf/tooling/bkf-json.md)). |
| `AGENTS.md` | Any folder | Instructions for agents. The root one is their entry to the repository and is tracked. In another folder, track it only if the map should list it. |
| `feedback.md` | Root, or a folder with a map | What went wrong in the agents' work, to improve skills, documents and tools later. |
| `ideas.md` | Root, or a folder with a map | Ideas of the user or of agents, for later. |
| `readme.md` | Root | A presentation for people. Maps never list it. |
| `notes.md`, `notes2.md`, `notes3.md`... | Root | The user's private notes. They are not documents: they carry no `bkf` field and nothing links to them. Any other name or folder makes an ordinary Markdown file. |
| `ext-schema.yaml` | Root | The shape of the [repository's own fields](#repository-fields-ext). |
| `tag-vocabulary.yaml` | Root | The [tags the repository agreed on](#tag-vocabulary). |
| `search.yaml` | Root | Text files attached to documents, for `bkf search`. |

## Repository fields (`ext`)

A repository whose documents need fields of their own puts them under `ext`, in documents
with `bkf: document`. They never sit beside the BKF fields, so a future BKF field cannot
collide with them.

```yaml
---
bkf: document
description: "Why the pipeline uses queues instead of polling."
tags: [architecture]
ext:
  type: decision
  number: 14
---
```

`ext-schema.yaml` says what `ext` may hold. It is a
[JSON Schema](https://json-schema.org/draft/2020-12) (draft 2020-12) written in YAML, one
for the whole repository, and it describes `ext` as a property:

```yaml
$schema: https://json-schema.org/draft/2020-12/schema
type: object
properties:
  ext:
    type: object
    required: [type]
    unevaluatedProperties: false
    properties:
      type: {enum: [decision, guide]}
      number: {type: integer}
    allOf:
      - if: {properties: {type: {const: decision}}}
        then: {required: [number]}
```

- Without `unevaluatedProperties: false`, any invented field passes. Do not use
  `additionalProperties` for this: inside an `if` or `then` it does not see the properties
  declared outside.
- When documents have different shapes, tell them apart by a field inside `ext`, with `if`
  and `then` as above.
- Reference the file from the root map's artifact references.

## Tag vocabulary

Without `tag-vocabulary.yaml`, any tag is accepted. With it, every tag in use is one of its
keys. Each key lists its synonyms, which may be none:

```yaml
ai: [artificial intelligence, inteligência artificial]
thesis: []
```

`bkf search` also finds a document by the synonyms of its tags.

## Links

- Link to a file in the repository by its path from the root, starting with `/`:
  `[customers](/tables/customers.md)`.
- Write a space in a path as `%20`: with a plain space, Markdown sees no link and nothing
  reports it.
- Link to the web with the full URL; nobody checks that the page exists.
- Say in the sentence how the two documents relate; the link alone does not.

## Versions

`bkf_version` changes only when an existing bundle has to change to stay conformant.
