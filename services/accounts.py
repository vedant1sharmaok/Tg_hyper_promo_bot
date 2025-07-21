from database import db

accounts_col = db.accounts

# Function to save a new account
async def save_account(user_id, session_str, phone, username, is_active=True):
    await accounts_col.insert_one({
        "owner_id": user_id,
        "session_string": session_str,
        "phone": phone,
        "username": username,
        "active": is_active
    })

# Function to get all accounts linked to a user
async def get_user_accounts(user_id):
    return await accounts_col.find({"owner_id": user_id}).to_list(length=100)

# Function to remove an account by user_id and phone
async def remove_account(user_id, phone):
    """
    Removes an account by phone number and user ID.
    Returns True if the account was found and removed, False otherwise.
    """
    account = await accounts_col.find_one({"owner_id": user_id, "phone": phone})
    
    if account:
        await accounts_col.delete_one({"owner_id": user_id, "phone": phone})
        return True  # Account removed successfully
    else:
        return False  # Account not found

# Function to check if an account is already linked by user_id and phone
async def check_duplicate_account(user_id, phone):
    """
    Checks if an account is already linked to the user by phone number.
    Returns True if the account exists, False otherwise.
    """
    account = await accounts_col.find_one({"owner_id": user_id, "phone": phone})
    
    if account:
        return True  # Duplicate found
    else:
        return False  # No duplicate found
    
