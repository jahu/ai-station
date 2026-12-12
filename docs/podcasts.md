# Retell a podcast in Chat

Choose **Auto** in Chat and use a local text model. The station also needs
Whisper and Fish S2 Pro. Use material and a narrator's voice you have
permission to use.

1. Choose **Add podcast** for an MP3 or MP4. **Podcast from Library** reuses
   an audio episode. **Videos from Library** works for an existing MP4.
   Alternatively, paste the public media link into the same message and turn
   on Web. A page that only describes an episode cannot supply the recording.
2. Choose **Add recording** or **Recordings from Library** for a separate short,
   clear sample of the narrator. This sample sets the voice.
3. Ask for the complete episode in fresh wording, including any language or
   delivery preferences. For example, try the following request.

> Retell this entire episode in the selected voice. Keep the arguments, names,
> figures, examples and qualifications in order. Use natural Polish and return
> a single MP3.

Chat shows the number of sections transcribed and reviewed, then counts completed
narration takes. Use **Download MP3** in the conversation or open the finished
audio in Library. One narrator covers all speakers. The duration may change
with the delivery and language.
The new recording contains speech without the original music or effects.

## Limits and checks

- The source can be up to 4 GiB and four hours of decoded speech, including
  half-hour and hour-long recordings. Use mono or stereo audio at 8–96 kHz.
  The first audio track supplies the episode. Files bypass the short recording
  upload limit only through **Add podcast**.
- A public link must resolve to an accessible recording or a supported public
  video. Private feeds, login pages, live broadcasts and playlists are outside
  this workflow. Attach a file if a platform blocks playback.
- The worker splits the continuous PCM stream near pauses. Whisper transcribes
  each part. The local editor can repair misheard words in context. Edits
  must match a unique passage and preserve its digits. A separate review pass
  checks the draft against the transcript before narration. If repeated drafts
  fail review, the episode stops. Recognition and model review can miss errors.
  Listen for names, speaker attribution, numbers and transitions before sharing.
- Synthesis uses the same reference and engine for each take. The MP3 encoder
  writes one stream, then the worker decodes it and checks the sample count.
  A partial recording cannot satisfy the Chat request.
- Allow free disk space for the source, decoded speech, narrated takes and the
  export. Long episodes can take hours. The Chat workflow has a 24-hour limit.
  Use Stop to cancel. Native work and network downloads are never automatically
  replayed after an uncertain interruption.
