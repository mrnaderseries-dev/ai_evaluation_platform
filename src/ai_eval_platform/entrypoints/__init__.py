"""Runtime entry points for the AI Evaluation Platform.

Each runtime has its own module with a ``main()`` entry point and a
composition-root function that builds only the dependencies of that runtime.
Starting one runtime never starts another.
"""
