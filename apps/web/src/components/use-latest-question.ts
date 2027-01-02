"use client";

import { useCallback, useEffect, useRef } from "react";

/** What is left above the latest question when it is brought to the top. */
const QUESTION_MARGIN_PX = 12;

/**
 * Brings the latest question to the top of the conversation, its answer under it.
 *
 * Following the end instead left a long answer's first lines above the view.
 * While the answer is too short to fill the view this follows it; once the
 * question is at the top it stops, so reading on is never pulled back.
 *
 * `turns` and `busy` are what changes the conversation's height. Call `restart`
 * for each new question, and when another conversation is opened.
 */
export function useLatestQuestion(turns: readonly unknown[], busy: boolean) {
  const canvasRef = useRef<HTMLDivElement>(null);
  const questionRef = useRef<HTMLDivElement>(null);
  const isPlaced = useRef(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    const question = questionRef.current;
    if (!canvas || !question || isPlaced.current) return;
    const above = question.getBoundingClientRect().top - canvas.getBoundingClientRect().top;
    const top = canvas.scrollTop + above - QUESTION_MARGIN_PX;
    isPlaced.current = top <= canvas.scrollHeight - canvas.clientHeight;
    canvas.scrollTo({ top, behavior: "smooth" });
  }, [turns, busy]);

  const restart = useCallback(() => {
    isPlaced.current = false;
  }, []);
  return { canvasRef, questionRef, restart };
}
