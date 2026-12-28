interface ExampleState {
  turnIndex: number;
  finished: boolean;
}

type ExampleAction = "next" | "back" | "restart";

export function initialExample(): ExampleState {
  return { turnIndex: 0, finished: false };
}

export function stepExample(state: ExampleState, action: ExampleAction, turnCount: number): ExampleState {
  switch (action) {
    case "next":
      if (state.finished || turnCount === 0) return state;
      if (state.turnIndex === turnCount - 1) return { ...state, finished: true };
      return { turnIndex: state.turnIndex + 1, finished: false };
    case "back":
      if (state.finished) return { ...state, finished: false };
      if (state.turnIndex === 0) return state;
      return { turnIndex: state.turnIndex - 1, finished: false };
    case "restart":
      return initialExample();
  }
}
