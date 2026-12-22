from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from backend.services.auth_service import register_user, authenticate_user

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate user and store session."""
    if request.method == "POST":
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        user, error = authenticate_user(email, password)
        if error:
            flash(error, "danger")
            return render_template("login.html"), 401

        session.permanent = True
        session["user_id"] = user.id
        session["user_email"] = user.email
        session["user_name"] = user.full_name
        flash(f"Welcome back, {user.full_name}!", "success")
        return redirect(url_for("main.index"))

    return render_template("login.html")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Register a new user and start a session."""
    if request.method == "POST":
        full_name = request.form.get("full_name", "")
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        user, error = register_user(full_name, email, password)
        if error:
            flash(error, "danger")
            return render_template("register.html"), 400

        session.permanent = True
        session["user_id"] = user.id
        session["user_email"] = user.email
        session["user_name"] = user.full_name
        flash(f"Account created for {user.full_name}!", "success")
        return redirect(url_for("main.index"))

    return render_template("register.html")


@auth_bp.route("/logout")
def logout():
    """Clear user session."""
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("main.index"))
