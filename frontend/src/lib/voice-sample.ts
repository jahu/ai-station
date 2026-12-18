/** Convert a bounded browser microphone take into the existing mono WAV upload format. */
export function pcmWave(samples: Float32Array, rate: number) {
  if (samples.length < rate || samples.length > rate * 30)
    throw new Error("Record between one and thirty seconds.");
  const output = new ArrayBuffer(44 + samples.length * 2);
  const bytes = new Uint8Array(output);
  const view = new DataView(output);
  const tag = (offset: number, text: string) =>
    bytes.set(new TextEncoder().encode(text), offset);
  tag(0, "RIFF");
  view.setUint32(4, output.byteLength - 8, true);
  tag(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  tag(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    view.setInt16(
      44 + 2 * i,
      Math.round(Math.max(-1, Math.min(1, samples[i])) * 32767),
      true,
    );
  }
  return output;
}
export async function voiceSample(file: File) {
  const rate = 24000;
  const context = new OfflineAudioContext(1, 1, rate);
  const source = await context.decodeAudioData(await file.arrayBuffer());
  const samples = source.getChannelData(0).slice(0, rate * 30);
  if (source.numberOfChannels > 1) {
    const right = source.getChannelData(1);
    for (let i = 0; i < samples.length; i++)
      samples[i] = (samples[i] + right[i]) / 2;
  }
  return new File([pcmWave(samples, rate)], "Voice sample.wav", {
    type: "audio/wav",
  });
}
