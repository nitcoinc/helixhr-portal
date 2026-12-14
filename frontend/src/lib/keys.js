/** True for an Enter that means "submit". The Enter that confirms an IME
 * composition (Japanese, Chinese, Indic transliteration) reports
 * `isComposing`, and Safari reports it as `keyCode 229` instead. */
export function isSubmitEnter(event) {
  return event.key === 'Enter' && !event.isComposing && event.keyCode !== 229
}
