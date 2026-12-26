import { HighlightStyle, syntaxHighlighting } from '@codemirror/language'
import { EditorView } from '@codemirror/view'
import { tags as t } from '@lezer/highlight'

/** The code editor in the app's colors: green for the language, lilac for text values, grey for comments. */
export const editorTheme = [
  EditorView.theme({
    '&': { color: 'var(--ink)', backgroundColor: 'var(--panel)' },
    '&.cm-focused': { outline: 'none' },
    '.cm-content, .cm-gutters': { fontFamily: 'var(--mono)', lineHeight: '1.62' },
    '.cm-gutters': { backgroundColor: 'var(--panel)', color: '#84918a', border: 'none' },
    '.cm-activeLine': { backgroundColor: '#f1f6f2' },
    '.cm-activeLineGutter': { backgroundColor: '#f1f6f2', color: 'var(--ink)' },
    '.cm-selectionBackground, &.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground': { backgroundColor: '#cfe6da' },
    '.cm-cursor': { borderLeftColor: 'var(--brand)', borderLeftWidth: '2px' },
    '.cm-foldPlaceholder': { backgroundColor: 'var(--soft)', border: 'none', color: 'var(--muted)' },
    '.cm-tooltip': { border: '1px solid var(--line)', borderRadius: '10px', backgroundColor: 'var(--panel)', overflow: 'hidden', boxShadow: '0 8px 24px rgba(15,59,46,.16)' },
    '.cm-tooltip-autocomplete ul li[aria-selected]': { backgroundColor: 'var(--brand)', color: '#fff' },
  }),
  syntaxHighlighting(HighlightStyle.define([
    { tag: [t.keyword, t.operatorKeyword, t.modifier], color: '#17694f', fontWeight: '600' },
    { tag: [t.string, t.special(t.string)], color: '#6a45b8' },
    { tag: [t.number, t.bool, t.null], color: '#a34411' },
    { tag: [t.comment, t.lineComment, t.blockComment], color: '#6f7b75', fontStyle: 'italic' },
    { tag: [t.typeName, t.standard(t.name), t.function(t.variableName)], color: '#1f5f86' },
    { tag: [t.propertyName, t.definition(t.propertyName)], color: '#17694f' },
    { tag: t.invalid, color: 'var(--bad)' },
  ])),
]
