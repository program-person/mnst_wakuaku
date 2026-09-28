export type NumberedIcon = {
  key: string;
  number: number | null;
  brightness: number;
  include: boolean;
};

/** 同じ図鑑Noは明るい画像を残し、同率なら入力順で先にある画像を残す。 */
export function duplicateIconKeys(icons: NumberedIcon[]): Set<string> {
  const preferred = new Map<number, NumberedIcon>();
  for (const icon of icons) {
    if (!icon.include || icon.number === null) continue;
    const previous = preferred.get(icon.number);
    if (!previous || icon.brightness > previous.brightness) preferred.set(icon.number, icon);
  }

  return new Set(
    icons
      .filter((icon) => icon.include && icon.number !== null && preferred.get(icon.number)?.key !== icon.key)
      .map((icon) => icon.key),
  );
}

/** 既存画像と再送画像を内容で比較する。明るさだけでは別画像を誤って飛ばすため。 */
export async function sameBlobContent(first: Blob, second: Blob): Promise<boolean> {
  if (first.size !== second.size) return false;
  const [firstBytes, secondBytes] = await Promise.all([first.arrayBuffer(), second.arrayBuffer()]);
  const firstView = new Uint8Array(firstBytes);
  const secondView = new Uint8Array(secondBytes);
  for (let index = 0; index < firstView.length; index++) {
    if (firstView[index] !== secondView[index]) return false;
  }
  return true;
}
