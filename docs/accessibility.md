# Accessibility

What is checked by machine on every build, what only a person with a screen reader can check, and
a 10-minute NVDA checklist for the three tasks that matter most.

## Checked automatically (CI and the live walk)

`products/claims-onboarding/tests/test_ui_a11y.py`, in a real browser, on every screen, signed out
and signed in:

- **axe-core** (4.14, via `axe-playwright-python`) with the WCAG 2.0/2.1 A and AA rules and best
  practices. It **fails the build on any serious or critical issue**, which includes colour
  contrast, form labels, names for controls, landmarks and ARIA use.
- **Keyboard focus:** every visible control is reachable with <kbd>Tab</kbd>, the focus is visible,
  and the order is the reading order (no keyboard trap on the way round).
- **Zoom and reflow:** at a 640 px viewport (200 % zoom of a 1280 px window) and 320 px (400 %,
  WCAG 1.4.10) no page scrolls sideways, no control is cut off, and axe still finds nothing
  serious. A table may scroll inside its own box; that box is focusable and named.
- The sliding session's warnings use `role="alert"` (tested), and every failed action shows an
  alert with the reason and the next step (tested).

Not covered by machines: whether the announcements make sense when read aloud, and whether the
order of the content tells a sensible story. That is what the checklist below is for.

## NVDA checklist (about 10 minutes)

**Set up (1 min).** NVDA with Firefox or Chrome. Open the demo URL, which is the link in the
README. Keep your hands off the mouse. Useful NVDA keys (browse mode): <kbd>H</kbd> next heading,
<kbd>D</kbd> next landmark, <kbd>F</kbd> next form field, <kbd>B</kbd> next button, <kbd>T</kbd>
next table (add <kbd>Shift</kbd> to go back), <kbd>NVDA+Space</kbd> switch between browse and
focus mode, <kbd>NVDA+F7</kbd> the elements list.

Mark each line **pass**, **fail** or **partly**, and write a note for anything that is not a pass.

### A. Sign in and upload a file (4 min)

| # | Do | You should hear | Result |
|---|---|---|---|
| A1 | Load the home page, press <kbd>D</kbd> and <kbd>H</kbd> | A banner, navigation, main; the page heading, "Walkthrough" and the results as headings | |
| A2 | Open **Intake** from the navigation | The page title and "Intake" heading; the sign-in card says "Sign in" | |
| A3 | Tab to the guest list and use **Use** on `demo-analyst`, then **Sign in** | "Signed in as demo/demo-analyst, analyst" in the header; focus is not lost | |
| A4 | Open **Upload a new file** (a details control: "collapsed", then "expanded") | Its state is announced when you open it | |
| A5 | Tab through **Client**, **File**, **Upload** | Each field is announced with its label ("Client combo box", "File button") | |
| A6 | Choose a client and a sample file, press **Upload** | After a moment the report is read out (a polite live region): accepted or the reason it was rejected | |
| A7 | Choose an **empty** file and press **Upload** | An alert is read at once: the file is empty and "choose a file that isn't empty" | |

### B. Approve a mapping (3 min)

| # | Do | You should hear | Result |
|---|---|---|---|
| B1 | Open **Mapping**, <kbd>F</kbd> to the file list | "File combo box" and the file's name, client and status | |
| B2 | Press **Suggest without a model** (or **Suggest mappings**) | The buttons are unavailable until the list loads; then the table appears and a result is announced | |
| B3 | <kbd>T</kbd> into the table, move with <kbd>Ctrl+Alt+arrows</kbd> | Column headers (Column, Status, Suggestion, Confidence, Why, Decide) read with each cell | |
| B4 | Tab to a target field in the last column | "Target field for *heading*, combo box": the column it belongs to is named | |
| B5 | Tick **approve** on a suggestion, press **Save decisions** | A confirmation message appears in the page (for example that the file moved to Under review); is it announced, or do you have to go looking for it? | |
| B6 | Cause a failure on purpose (sign out in another tab, then press **Save decisions**) | An alert is read with the reason and what to do next | |

### C. Approve a letter (3 min)

| # | Do | You should hear | Result |
|---|---|---|---|
| C1 | As analyst open **Rules**, run the rules, press **Draft the letter** | The letter section with "Opening" and "Closing" boxes and **Save wording** | |
| C2 | Edit the opening and press **Save wording** | The wording is saved; note whether anything tells you so | |
| C3 | Sign out (**Switch user**) and sign in as `demo-manager` | The sign-in announces the new user and role | |
| C4 | Open the same file and press **Approve and send to the client** | The button is available for a manager who did not write the letter; note what is announced after you press it | |
| C5 | Try as the same person who wrote it | The button is unavailable and its reason is read ("another manager must approve it") | |

### Session timeout (optional, 1 min)

Leave the page untouched for 14 minutes. At 14 minutes an alert is read: you will be signed out
in 1 minute. Press any key: the alert goes away and you stay signed in. If you do nothing, at 15
minutes you are signed out and the sign-in card tells you why.

## Reporting a problem

Write down the screen, the step number, what NVDA said and what you expected, and open an issue
with the label `accessibility`. A step that fails on a rule axe also checks should become a test
in `test_ui_a11y.py` with the fix.

## Known limits

- The checks run on the seeded demo data, not on every possible state of every screen.
- The issue letter's HTML download is a document of its own with a small inline stylesheet; it has
  no scripts, and its own accessibility is not covered by the screen tests.
