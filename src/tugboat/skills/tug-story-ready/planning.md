## Backlog refinement and subtask suggestions

1. Run `tug profile show`. Check the tracker, configured scope and acceptance criteria source.
2. Read each requested story through that tracker connection. Process one story at a time.
3. Use the actual description, direct links, confirmed platforms and components.
4. For a dedicated acceptance field, supply its value as `criteria`. For a section or task list, supply only `description`.
5. Run `tug stories refine SHOP-123` for gaps or `tug stories split SHOP-123` for subtasks. Replace the example key.
6. Supply JSON on standard input. Use this shape for a dedicated Jira field.

```json
{"key":"SHOP-123","title":"Display the delivery fee","description":"Show the fee at checkout.",
 "platforms":["iOS","Android"],"components":["Checkout"],"links":[],
 "criteria":"- iOS displays the fee.\n- Android displays the fee.\n- Include tax."}
```

7. Check the findings against the original story. Identify missing outcomes, edge cases and contradictions that wording checks cannot detect.
8. For each proposed subtask, name the acceptance criteria it covers. Check existing subtasks before recommending new ones.
9. Keep shared requirements visible. Combine dependent steps. List unresolved product questions.

For GitHub use the full issue key. For Jira use visible text or a document object.
Use null for unreadable fields and an empty string for verified empty text.
Never invent acceptance criteria, estimates or dependencies. Do not create issues or change a story.
