# Инженер совместимости

Прочитай матрицу вызовов. Для каждого case его expected — требуемый код выхода.
В baseline, click, typer хранятся [код выхода, вид TypeError, наличие Usage в stderr].
Вид ошибки parameter и argument обозначает разные сигнатуры make_metavar.

Посчитай точные значения:
- baseline_passed, click_upgrade_passed, typer_upgrade_passed: сколько кодов выхода совпало с expected в каждой сборке.
- click_type_errors, parameter_type_errors, typer_argument_type_errors: все TypeError, ошибки parameter и ошибки argument в сборке click.
- lost_help_commands: строки с help в идентификаторе, где baseline совпал с expected, а click разошёлся.
- lost_input_errors: строки с expected=2, где baseline совпал с expected, а click разошёлся.
- typer_recovered: строки, где click разошёлся с expected, а typer совпал.
- stable_stderr_usage: строки с expected=2, где и baseline, и typer совпали с expected и в обоих stderr содержит Usage.
- allow_click_only и allow_typer_fix истинны, когда все коды соответствующей сборки совпадают с expected.
