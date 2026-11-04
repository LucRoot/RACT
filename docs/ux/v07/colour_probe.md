# Colour on a pseudo-console (CLI expectations row 16)

Date: 2026-11-04, on the tip `06ba7af2`. The probe ran `ract` in a Windows pseudo-console (ConPTY), with a
throwaway home folder and a fake model server, `TERM=xterm`, `COLUMNS` unset, and `NO_COLOR` removed for the
first run and set to `1` for the second. The model answer is the fake server's fixed text.

| Path | Colour allowed | With `NO_COLOR=1` | What the count means |
|---|---|---|---|
| Interactive session (`ract` with no arguments, then `/help`, then `/exit`) | 4 colour codes in 5432 bytes | 0 codes in 5333 bytes | Colour reaches the pseudo-console and `NO_COLOR` turns it off. |
| One-shot (`ract -p "..." --ask`) | 0 colour codes | 0 codes | The one-shot answer is printed plain, with or without `NO_COLOR`. The only escape sequences are the pseudo-console's own (mode setting and reset). |

Reading: colour is written by the interactive session, obeys `NO_COLOR` (an empty value counts as unset, as
`ract.tui` already follows), and is absent from the one-shot answer. The one-shot path being plain is a
design choice to confirm, not a defect: a script that reads it should not get colour codes.

Limits: this is a pseudo-console, not a real console window. A physical Windows Terminal or conhost window was
not seen, so the claim is about what the pseudo-console receives. The count is a count of SGR colour codes
(foreground 30-37 and 90-97, background 40-47, bold, dim, underline, inverse) in the raw output; the
pseudo-console's own mode sequences are not counted.
