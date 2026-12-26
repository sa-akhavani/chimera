FROM ruby:3.3-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
COPY ruby-rails/Gemfile .
RUN bundle install --jobs 4
COPY ruby-rails/app.rb .
EXPOSE 8080
CMD ["bundle", "exec", "ruby", "app.rb"]
