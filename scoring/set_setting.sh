#!/bin/bash
# set_setting.sh baseline|imp1|imp2|imp3|all
# Sets the three switches in the Luna yaml for one experiment setting, then prints them.
#   Improvement 1 = requirement-ledger memory (enable_memory), Improvement 2 = verification in the loop (verify_mode),
#   Improvement 3 = checkpoints with rollback (enable_checkpoints).
# The committed yaml is "all" (the final setup that staff replay).
set -euo pipefail
Y="$(cd "$(dirname "$0")/.." && pwd)/tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml"
case "${1:-}" in
  baseline) V='"off"';     M=false; C=false ;;
  imp1)     V='"off"';     M=true;  C=false ;;
  imp2)     V='"enforce"'; M=false; C=false ;;
  imp3)     V='"off"';     M=false; C=true  ;;
  all)      V='"enforce"'; M=true;  C=true  ;;
  *) echo "usage: $0 baseline|imp1|imp2|imp3|all" >&2; exit 1 ;;
esac
sed -i.bak -E "s/^  verify_mode: .*/  verify_mode: $V/; s/^  enable_memory: .*/  enable_memory: $M/; s/^  enable_checkpoints: .*/  enable_checkpoints: $C/" "$Y" && rm -f "$Y.bak"
grep -E "^  (verify_mode|enable_memory|enable_checkpoints):" "$Y"
