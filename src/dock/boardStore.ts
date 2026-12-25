/** The board and its schematic, for the page "Board". */
import { BoardWork } from '../shared/boardWork';
import { useObservable } from './observable';

export const board = new BoardWork();

export const useBoard = () => useObservable(board);
