"""隔离试读与正式生成共用板书和分段提示。"""

from server.app.services.reading_board import (
    board_prompt, bridge_prompt, checked_long_board, long_board_prompt, merge_board,
    paragraph_prompt,
)
from server.app.services.subject_writing import (
    contrast_examples, contrast_windows, order_evidence, order_suffix, reference_hints,
    source_hints, topic_prompt,
)
