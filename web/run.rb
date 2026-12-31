# frozen_string_literal: true

# Keep stdout and stderr private. Only structured observations cross the pipe.
load File.expand_path("../bin/forklab", __dir__)
stream = IO.for_fd(Integer(ENV.fetch("EVENT_FD")), "w")
stream.sync = true
experiment = Forklab::Experiment.new do |kind, data|
  # SQL diagnostics are useful in the worker journal but don't belong in the UI.
  next if data.dig(:result, :error)
  stream.puts JSON.generate([kind, data])
end
exit 1 unless experiment.run
