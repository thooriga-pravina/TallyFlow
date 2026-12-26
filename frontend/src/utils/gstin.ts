/** GST number (GSTIN) check, the same as the server's: 15 characters and a check character. */
const CHARS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ';

export const cleanGstin = (value: string) => value.replace(/\s+/g, '').toUpperCase();

function checkCharacter(first14: string): string {
  let total = 0;
  for (let i = 0; i < first14.length; i++) {
    const product = CHARS.indexOf(first14[i]) * (i % 2 ? 2 : 1);
    total += Math.floor(product / 36) + (product % 36);
  }
  return CHARS[(36 - (total % 36)) % 36];
}

/** '' when the number is fine (or empty), else what is wrong with it. */
export function gstinProblem(value: string): string {
  const text = cleanGstin(value);
  if (!text) return '';
  if (text.length !== 15) return `A GST number has 15 characters; this one has ${text.length}.`;
  if (!/^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]{3}$/.test(text)) return 'This is not the pattern of a GST number (for example 27AAPFU0939F1ZV).';
  if (checkCharacter(text.slice(0, 14)) !== text[14]) return 'This GST number has a typing mistake: its last character does not match the rest.';
  return '';
}

/** A party's GST number out of the {ledger name: number} map, ignoring case. */
export function gstinOf(numbers: Record<string, string> | undefined, party: string): string {
  const wanted = party.trim().toLowerCase();
  return Object.entries(numbers || {}).find(([name]) => name.trim().toLowerCase() === wanted)?.[1] || '';
}
