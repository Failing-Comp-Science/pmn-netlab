export const MAX_HISTORY_ENTRIES = 200;

/**
 * Compute terminal column display width for Unicode strings.
 * Handles surrogate pairs cleanly and assigns width 2 to wide CJK / fullwidth / emoji runes.
 */
export function charDisplayWidth(ch: string): number {
  const cp = ch.codePointAt(0);
  if (cp === undefined) return 0;
  if (cp < 0x20 || (cp >= 0x7f && cp < 0xa0)) return 0;
  // Wide East Asian & Emoji blocks
  if (
    (cp >= 0x1100 && cp <= 0x115f) ||
    cp === 0x2329 ||
    cp === 0x232a ||
    (cp >= 0x2e80 && cp <= 0xa4cf && cp !== 0x303f) ||
    (cp >= 0xac00 && cp <= 0xd7a3) ||
    (cp >= 0xf900 && cp <= 0xfaff) ||
    (cp >= 0xfe10 && cp <= 0xfe19) ||
    (cp >= 0xfe30 && cp <= 0xfe6f) ||
    (cp >= 0xff00 && cp <= 0xff60) ||
    (cp >= 0xffe0 && cp <= 0xffe6) ||
    (cp >= 0x1f300 && cp <= 0x1faf8) ||
    (cp >= 0x20000 && cp <= 0x3fffd)
  ) {
    return 2;
  }
  return 1;
}

export function stringDisplayWidth(text: string): number {
  let width = 0;
  for (const ch of text) {
    width += charDisplayWidth(ch);
  }
  return width;
}

function splitRunes(text: string): string[] {
  return Array.from(text);
}

export interface RedrawSnapshot {
  sequence: string;
  buffer: string;
  cursor: number;
}

/**
 * Compute visual (row, col) offset given a display width and terminal columns.
 */
export function rowColForWidth(
  totalDisplayWidth: number,
  cols: number
): { row: number; col: number } {
  const safeCols = Math.max(1, cols);
  return {
    row: Math.floor(totalDisplayWidth / safeCols),
    col: totalDisplayWidth % safeCols,
  };
}

/**
 * Generate ANSI cursor-control sequence to replace `prevBuffer`/`prevCursor` with
 * `nextBuffer`/`nextCursor` cleanly across line wraps, wide runes, and resizes.
 */
export function renderLineRedraw(
  prompt: string,
  prevBuffer: string,
  prevCursor: number,
  nextBuffer: string,
  nextCursor: number,
  cols: number
): string {
  const safeCols = Math.max(1, cols);
  const promptW = stringDisplayWidth(prompt);
  const prevRunes = splitRunes(prevBuffer);
  const nextRunes = splitRunes(nextBuffer);

  const prevCursorW =
    promptW + stringDisplayWidth(prevRunes.slice(0, Math.min(prevCursor, prevRunes.length)).join(""));
  const { row: prevRow } = rowColForWidth(prevCursorW, safeCols);

  const fullNextW = promptW + stringDisplayWidth(nextBuffer);
  const { row: endRow, col: endCol } = rowColForWidth(fullNextW, safeCols);

  const targetW =
    promptW + stringDisplayWidth(nextRunes.slice(0, Math.min(nextCursor, nextRunes.length)).join(""));
  const { row: targetRow, col: targetCol } = rowColForWidth(targetW, safeCols);

  let seq = "\r";
  if (prevRow > 0) {
    seq += `\x1b[${prevRow}A`;
  }
  seq += "\x1b[J"; // Erase from start of prompt to bottom of viewport
  seq += `${prompt}${nextBuffer}`;

  // If writing exact multiple of `cols` lands cursor cleanly on next row col 0 in xterm,
  // move up/left accurately to target (targetRow, targetCol).
  if (fullNextW > 0 && endCol === 0) {
    // Cursor is sitting at row = endRow (col 0) unless pending wrap; force wrap boundary check
    seq += " \b";
  }

  if (endRow > targetRow) {
    seq += `\x1b[${endRow - targetRow}A`;
  }
  seq += "\r";
  if (targetCol > 0) {
    seq += `\x1b[${targetCol}C`;
  }
  return seq;
}

/**
 * Pure, framework-agnostic terminal line editor state machine (buffer, cursor, history).
 */
export class LineEditor {
  private runes: string[] = [];
  private _cursor = 0; // Index in Unicode code points (runes), 0..runes.length
  private _history: string[] = [];
  private _historyIndex = -1;
  private _draft = "";
  private readonly maxHistory: number;

  constructor(maxHistory = MAX_HISTORY_ENTRIES) {
    this.maxHistory = maxHistory;
  }

  get buffer(): string {
    return this.runes.join("");
  }

  get cursor(): number {
    return this._cursor;
  }

  get length(): number {
    return this.runes.length;
  }

  get history(): readonly string[] {
    return this._history;
  }

  get historyIndex(): number {
    return this._historyIndex;
  }

  setBuffer(text: string, cursorPos?: number): void {
    this.runes = splitRunes(text);
    this._cursor =
      cursorPos === undefined
        ? this.runes.length
        : Math.max(0, Math.min(cursorPos, this.runes.length));
  }

  insertText(text: string): void {
    const incoming = splitRunes(text);
    if (incoming.length === 0) return;
    this.runes.splice(this._cursor, 0, ...incoming);
    this._cursor += incoming.length;
    this._historyIndex = -1;
  }

  moveLeft(): boolean {
    if (this._cursor <= 0) return false;
    this._cursor -= 1;
    return true;
  }

  moveRight(): boolean {
    if (this._cursor >= this.runes.length) return false;
    this._cursor += 1;
    return true;
  }

  moveHome(): boolean {
    if (this._cursor === 0) return false;
    this._cursor = 0;
    return true;
  }

  moveEnd(): boolean {
    if (this._cursor === this.runes.length) return false;
    this._cursor = this.runes.length;
    return true;
  }

  backspace(): boolean {
    if (this._cursor <= 0) return false;
    this.runes.splice(this._cursor - 1, 1);
    this._cursor -= 1;
    this._historyIndex = -1;
    return true;
  }

  deleteAtCursor(): boolean {
    if (this._cursor >= this.runes.length) return false;
    this.runes.splice(this._cursor, 1);
    this._historyIndex = -1;
    return true;
  }

  deleteWordBackward(): boolean {
    if (this._cursor <= 0) return false;
    let start = this._cursor;
    while (start > 0 && /\s/.test(this.runes[start - 1])) {
      start -= 1;
    }
    while (start > 0 && !/\s/.test(this.runes[start - 1])) {
      start -= 1;
    }
    if (start === this._cursor) return false;
    this.runes.splice(start, this._cursor - start);
    this._cursor = start;
    this._historyIndex = -1;
    return true;
  }

  deleteToStart(): boolean {
    if (this._cursor <= 0) return false;
    this.runes.splice(0, this._cursor);
    this._cursor = 0;
    this._historyIndex = -1;
    return true;
  }

  deleteToEnd(): boolean {
    if (this._cursor >= this.runes.length) return false;
    this.runes.splice(this._cursor, this.runes.length - this._cursor);
    this._historyIndex = -1;
    return true;
  }

  clearLine(): void {
    this.runes = [];
    this._cursor = 0;
    this._historyIndex = -1;
    this._draft = "";
  }

  historyPrev(): boolean {
    if (this._history.length === 0) return false;
    if (this._historyIndex === -1) {
      this._draft = this.buffer;
      this._historyIndex = this._history.length - 1;
    } else if (this._historyIndex > 0) {
      this._historyIndex -= 1;
    } else {
      return false;
    }
    this.runes = splitRunes(this._history[this._historyIndex] ?? "");
    this._cursor = this.runes.length;
    return true;
  }

  historyNext(): boolean {
    if (this._historyIndex === -1) return false;
    if (this._historyIndex < this._history.length - 1) {
      this._historyIndex += 1;
      this.runes = splitRunes(this._history[this._historyIndex] ?? "");
    } else {
      this._historyIndex = -1;
      this.runes = splitRunes(this._draft);
    }
    this._cursor = this.runes.length;
    return true;
  }

  recordHistory(command: string): void {
    const trimmed = command.replace(/\r/g, "").trimEnd();
    if (!trimmed.trim()) return;
    if (
      this._history.length === 0 ||
      this._history[this._history.length - 1] !== trimmed
    ) {
      this._history.push(trimmed);
      if (this._history.length > this.maxHistory) {
        this._history.shift();
      }
    }
    this._historyIndex = -1;
    this._draft = "";
  }
}

export function splitPasteLines(rawText: string): string[] {
  return rawText
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .split("\n")
    .map((line) => line.replace(/[ \t]+$/g, ""));
}
