# frozen_string_literal: true
# ruby-sinatra target: Rack::Multipart.
#
# Rack is the substrate under every Ruby web framework, so this target and
# ruby-rails share a parser. The pairing is deliberate: it separates Rack's
# parsing from Rails' parameter layer on top of it.

require 'sinatra/base'
require 'json'
require 'rack'

TARGET = 'ruby-sinatra'
MAX_VALUE = 4096

def mk_field(name, value, kind = 'text', filename = nil)
  text = value.nil? ? '' : value.to_s.dup.force_encoding('BINARY')
  {
    'name' => name.to_s.dup.force_encoding('BINARY'),
    'value' => text[0, MAX_VALUE],
    'kind' => kind,
    'filename' => filename&.to_s,
    'value_truncated' => text.bytesize > MAX_VALUE
  }
end

class Echo < Sinatra::Base
  set :show_exceptions, false
  set :raise_errors, false
  set :logging, false

  # Every method, every path -- method interchangeability replays the matrix.
  %i[get post put delete patch options head].each do |verb|
    send(verb, '/*') { echo }
    send(verb, '/') { echo }
  end

  def echo
    fields = []
    parse_error = nil
    body_len = 0

    begin
      # Do NOT read the body first. Rack's multipart parser consumes the input
      # stream, and WEBrick's input object does not even implement `rewind`, so
      # reading first makes every request fail in the harness rather than in
      # the parser under test. Length comes from the header instead.
      body_len = request.content_length.to_i

      # request.params merges query and body into one Hash, collapsing
      # duplicates. POST-only params keep Rack's own ordering.
      params = request.POST
      params.each do |name, value|
        if value.is_a?(Hash) && value.key?(:tempfile)
          content = value[:tempfile].read
          fields << mk_field(name, content, 'file', value[:filename])
        elsif value.is_a?(Array)
          value.each { |v| fields << mk_field(name, v, 'text') }
        else
          fields << mk_field(name, value, 'text')
        end
      end
    rescue StandardError, EOFError => e
      parse_error = "#{e.class}: #{e.message}"[0, 400]
    end

    doc = {
      'target' => TARGET,
      'lang' => 'ruby',
      'framework' => 'sinatra',
      'framework_version' => Sinatra::VERSION,
      'parser' => 'rack-multipart',
      'request_id' => request.env['HTTP_X_CHIMERA_ID'].to_s,
      'method' => request.request_method.to_s,
      'path' => request.path_info.to_s,
      'content_type' => request.content_type,
      'body_len' => body_len,
      'fields' => fields,
      'parse_error' => parse_error
    }

    content_type 'application/json'
    status 200
    JSON.generate(doc, ascii_only: true)
  end

  error do
    # A Rack- or Sinatra-level failure must still come back as a report.
    content_type 'application/json'
    status 200
    JSON.generate({
      'target' => TARGET, 'lang' => 'ruby', 'framework' => 'sinatra',
      'parser' => 'rack-multipart', 'fields' => [],
      'parse_error' => "framework error: #{env['sinatra.error']&.message}"[0, 400]
    }, ascii_only: true)
  end
end

# PORT is honoured so the fleet also runs under host networking, where every
# target shares one namespace and cannot all bind 8080.
PORT = Integer(ENV.fetch('PORT', '8080'))

Echo.run!(host: '0.0.0.0', port: PORT, server: :webrick) if __FILE__ == $PROGRAM_NAME
