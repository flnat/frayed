# The entry tests run in their containers, against projects that are not installed
# here. This keeps `pytest benchmark` from collecting them.
collect_ignore = ["entries", "setup_check", "stand_ins"]
