/** Length as the API counts it: after trimming, in characters (code points), not UTF-16 units. */
export function characterCount(text: string): number {
  return [...text.trim()].length
}
