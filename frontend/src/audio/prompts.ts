export type PromptStyle = 'calm' | 'energetic' | 'question' | 'numbers' | 'emphasis' | 'technical' | 'phonetic';

export interface RecordingPrompt {
  id: string;
  text: string;
  style: PromptStyle;
  /** Delivery guidance shown under the sentence. */
  direction: string;
}

/**
 * 15 original sentences covering varied phonemes (incl. th, sh, zh, r/l clusters),
 * questions, emphasis, numbers, general technical terms, and calm vs energetic delivery.
 */
export const RECORDING_PROMPTS: readonly RecordingPrompt[] = [
  {
    id: 'p01',
    style: 'calm',
    text: "Good morning, and welcome. Today we'll take our time and work through each idea step by step.",
    direction: 'Calm and warm, like opening a lesson.',
  },
  {
    id: 'p02',
    style: 'phonetic',
    text: 'The quick brown fox jumps over the lazy dog beside the quiet riverbank.',
    direction: 'Natural pace, clear consonants.',
  },
  {
    id: 'p03',
    style: 'question',
    text: 'Have you ever wondered why the sky looks blue at noon but orange at sunset?',
    direction: 'Curious tone, let your voice rise at the end.',
  },
  {
    id: 'p04',
    style: 'numbers',
    text: 'Your order number is 4,782, and it should arrive on March 21st at 9:45 in the morning.',
    direction: 'Read the numbers the way you would say them aloud.',
  },
  {
    id: 'p05',
    style: 'emphasis',
    text: "I didn't say she stole the money. I said she borrowed it.",
    direction: 'Stress the word "borrowed".',
  },
  {
    id: 'p06',
    style: 'energetic',
    text: "That's fantastic news! We finished the whole project two weeks ahead of schedule!",
    direction: 'Excited and upbeat.',
  },
  {
    id: 'p07',
    style: 'technical',
    text: 'Encrypt the database backup, verify the checksum, then upload it to the storage bucket.',
    direction: 'Clear, instructional delivery.',
  },
  {
    id: 'p08',
    style: 'phonetic',
    text: 'Thirty-three thoughtful thinkers gathered together on Thursday to share their theories.',
    direction: 'Take care with each "th" sound.',
  },
  {
    id: 'p09',
    style: 'phonetic',
    text: 'She sells seashells by the seashore, and the shells she sells are surely genuine.',
    direction: 'Steady pace, crisp "s" and "sh" sounds.',
  },
  {
    id: 'p10',
    style: 'phonetic',
    text: 'The measure of pleasure in a leisurely vision of azure skies is hard to put into words.',
    direction: 'Relaxed and descriptive.',
  },
  {
    id: 'p11',
    style: 'question',
    text: 'Would you prefer coffee, tea, or orange juice with your breakfast this morning?',
    direction: 'Friendly question with a natural list rhythm.',
  },
  {
    id: 'p12',
    style: 'numbers',
    text: 'Prices rose by 3.5 percent in 2023, then fell by nearly half that amount the following year.',
    direction: 'Informative, like presenting a chart.',
  },
  {
    id: 'p13',
    style: 'calm',
    text: 'The old lighthouse keeper climbed the winding stairs, lit the lamp, and watched the ships glide home.',
    direction: 'Storytelling voice, unhurried.',
  },
  {
    id: 'p14',
    style: 'technical',
    text: 'The API returns JSON over HTTPS, and every request is logged with a unique ID.',
    direction: 'Spell out acronyms letter by letter where you normally would.',
  },
  {
    id: 'p15',
    style: 'calm',
    text: 'Thank you for listening. Remember, steady practice is the key to lasting progress.',
    direction: 'Warm and reassuring, like closing a lesson.',
  },
];
