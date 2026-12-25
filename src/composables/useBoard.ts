/** The board and its schematic, for the window.  Use `useObserved` to render it. */
import { BoardWork } from '../shared/boardWork';

const board = new BoardWork();

export function useBoard() {
  board.start();
  return board;
}
