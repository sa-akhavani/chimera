# frozen_string_literal: true
# ruby-rails target: ActionDispatch over Rack::Multipart.
#
# A single-file Rails application. The full framework is not needed -- what is
# needed is ActionDispatch::Request's parameter layer, which is where Rails
# differs from bare Rack: it re-keys nested names like a[b], applies its own
# encoding handling, and wraps Rack's parse errors in its own.

require 'action_dispatch'
require 'action_controller'
require 'json'
require 'rack'

TARGET = 'ruby-rails'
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

class EchoApp
  def call(env)
    request = ActionDispatch::Request.new(env)
    fields = []
    parse_error = nil
    body_len = 0

    begin
      # Do NOT read the body first: ActionDispatch's parser consumes the input
      # stream, and a consumed stream makes it raise "bad content body" for
      # every request -- indistinguishable, from the outside, from a very
      # strict parser. Length comes from the header instead.
      body_len = env['CONTENT_LENGTH'].to_i

      # request_parameters is ActionDispatch's body-parameter view: Rack parses,
      # Rails re-keys. Both layers can raise, and either is a real result.
      request.request_parameters.each do |name, value|
        case value
        when ActionDispatch::Http::UploadedFile
          fields << mk_field(name, value.read, 'file', value.original_filename)
        when Array
          value.each { |v| fields << mk_field(name, v, 'text') }
        when Hash
          fields << mk_field(name, JSON.generate(value), 'text')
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
      'framework' => 'rails',
      'framework_version' => (defined?(ActionPack::VERSION::STRING) ? ActionPack::VERSION::STRING : 'unknown'),
      'parser' => 'actiondispatch',
      'request_id' => env['HTTP_X_CHIMERA_ID'].to_s,
      'method' => (begin
        request.request_method.to_s
      rescue StandardError
        env['REQUEST_METHOD'].to_s
      end),
      'path' => env['PATH_INFO'].to_s,
      'content_type' => env['CONTENT_TYPE'],
      'body_len' => body_len,
      'fields' => fields,
      'parse_error' => parse_error
    }

    body = JSON.generate(doc, ascii_only: true)
    [200, { 'content-type' => 'application/json', 'content-length' => body.bytesize.to_s }, [body]]
  rescue StandardError => e
    # Nothing above may escape: a 500 would read as reject_server and hide
    # whether the parser ever ran.
    body = JSON.generate({
      'target' => TARGET, 'lang' => 'ruby', 'framework' => 'rails',
      'parser' => 'actiondispatch', 'fields' => [],
      'parse_error' => "framework error: #{e.class}: #{e.message}"[0, 400]
    }, ascii_only: true)
    [200, { 'content-type' => 'application/json' }, [body]]
  end
end

if __FILE__ == $PROGRAM_NAME
  require 'webrick'
  require 'rackup'
  Rackup::Handler::WEBrick.run(
    EchoApp.new,
    Host: '0.0.0.0', Port: Integer(ENV.fetch('PORT', '8080')),
    Logger: WEBrick::Log.new(File::NULL),
    AccessLog: []
  )
end
